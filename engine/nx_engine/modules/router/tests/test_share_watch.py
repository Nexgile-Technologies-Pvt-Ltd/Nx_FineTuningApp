"""The watch on expensive models (RTR-17). All traffic is made up, see share_simulation.py."""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from nx_gateway.log import Result as GatewayResult
from sqlalchemy import func, select

from nx_engine.contracts.router import TOPIC_SHARE_ALERT, ModelKind, RouterNotFoundError
from nx_engine.contracts.security import THE_APP, AuditCategory
from nx_engine.modules.router import share_math
from nx_engine.modules.router.agents import AgentNotAllowedError, KeyValues
from nx_engine.modules.router.models import DecisionRow, ShareCountRow
from nx_engine.modules.router.share_alerts import (
    ShareAlert,
    ShareAlertError,
    ShareAlertKind,
    ShareAlertState,
    ShareScope,
)
from nx_engine.modules.router.share_math import Counted, Rise, slot_of

from .share_simulation import play
from .support import World
from .test_log import item

NOW = datetime(2026, 12, 25, 10, 30, tzinfo=UTC)
HOUR = timedelta(hours=1)
TRIAGE, LETTERS = "sample-triage", "sample-letters"


@pytest.fixture(autouse=True)
def ready(world: World) -> None:
    world.now = NOW
    world.router.change_listen(17860, network_access=False)


# The arithmetic


def test_the_lower_bound_is_that_of_wilson() -> None:
    # The same numbers as in the formula, worked out by hand for 9 of 10.
    z2 = 3.5**2
    middle = 0.9 + z2 / 20
    spread = 3.5 * math.sqrt(0.09 / 10 + z2 / 400)
    assert share_math.lower_bound(Counted(10, 9)) == pytest.approx(
        (middle - spread) / (1 + z2 / 10)
    )
    assert share_math.lower_bound(Counted()) == 0.0
    assert share_math.lower_bound(Counted(1000, 900)) > 0.86
    assert share_math.lower_bound(Counted(1000, 900), 10) < 0.80


def test_requests_that_come_in_clumps_say_less() -> None:
    alone = [Counted(10, n % 2) for n in range(1000)]
    clumps = [Counted(10, 10 if n % 20 == 0 else 0) for n in range(1000)]
    assert share_math.clumps_in(alone, 2) == 1.0
    assert share_math.clumps_in(clumps, 1) == 1.0, "one strange hour of ten does not count"
    often = [Counted(10, 10 if n % 5 == 0 else 0) for n in range(1000)]
    assert share_math.clumps_in(often, 1) > 5
    assert share_math.clumps_in([], 2) == share_math.clumps_in([Counted(5, 5)] * 9, 2) == 1.0


def test_a_rise_that_was_there_before_is_no_news() -> None:
    quiet = [Counted(20, 1)] * 500
    rise = Rise(slots=2, now=Counted(200, 180), before=Counted(10_000, 500))
    assert share_math.is_news(rise, quiet)
    last_night = [*quiet[:100], Counted(100, 95), Counted(100, 95), *quiet[:300]]
    assert not share_math.is_news(rise, last_night)
    assert not share_math.is_news(rise, quiet, allowed=0.9)


def test_the_begin_of_a_rise_and_who_makes_it() -> None:
    last = [Counted(20, 1)] * 10 + [Counted(30, 15)] * 4
    assert share_math.began(last, 0.05) == 3
    rise = Rise(slots=4, now=Counted(120, 60), before=Counted(1000, 50))
    assert share_math.carries(rise, {"a": Counted(60, 58), "b": Counted(60, 2)}) == "a"
    assert share_math.carries(rise, {"a": Counted(60, 30), "b": Counted(60, 30)}) is None
    assert share_math.most_in_an_hour([Counted(9, 1)] * 8 + [Counted(9, 4)] * 2) == 12
    assert share_math.most_in_an_hour([]) == 0


# The simulation, with a few of its cases. The whole one is in docs/decisions/E19.13.md.


@pytest.mark.parametrize("seed", [0, 1])
def test_an_attack_from_one_key_is_found(seed: int) -> None:
    found = play("small, one key, 20 an hour", seed, timedelta(days=1, hours=6))
    assert (found.alarms, found.false_alarms) == (1, 0), found.names
    assert found.minutes is not None and found.minutes < 12 * 60


def test_an_attack_that_is_spread_over_many_keys_is_found() -> None:
    found = play("small, spread over 3 keys, 30 an hour", 0, timedelta(days=1, hours=6))
    assert found.alarms >= 1 and found.false_alarms == 0, found.names
    assert found.minutes is not None and found.minutes < 12 * 60


def test_normal_days_give_no_alarm() -> None:
    found = play("small, normal week", 0, timedelta(days=2))
    assert found.names == ()


# The alerts


class Office:
    """Two agents that send requests evenly, so that the numbers are easy to check."""

    def __init__(self, world: World) -> None:
        self.world = world
        agents = [world.add_agent(None, name=f"Sample: {name}") for name in ("Web", "Mail")]
        self.web, self.mail = (world.router.add_key(agent)[0].id for agent in agents)
        for hour in range(14 * 24):
            at = NOW - timedelta(days=14, hours=1) + hour * HOUR
            self.send(at, self.web, TRIAGE, 20, 1)
            self.send(at, self.mail, LETTERS, 20, 1)

    def send(self, at: datetime, key_id: str, task: str, requests: int, expensive: int) -> None:
        counts = Counter(
            {
                (slot_of(at), key_id, task, True): expensive,
                (slot_of(at), key_id, task, False): requests - expensive,
            }
        )
        with self.world.database.session() as session:
            self.world.router.share_watch.add(session, +counts)

    def look(self, at: datetime = NOW) -> list[ShareAlert]:
        self.world.now = at
        self.world.router.share_watch.look()
        return self.world.router.share_alerts.open_ones()


@pytest.fixture
def office(world: World) -> Office:
    return Office(world)


def test_a_rise_gives_one_alert_and_nothing_else_happens(world: World, office: Office) -> None:
    assert office.look() == []
    office.send(NOW, office.web, TRIAGE, 100, 90)
    [alert] = office.look()
    assert (alert.kind, alert.scope) == (ShareAlertKind.SHARE, ShareScope.KEY)
    assert alert.scope_id == office.web
    assert alert.usual_share == pytest.approx(0.05)
    assert not alert.is_new
    assert (alert.requests, alert.expensive, alert.usual_per_hour) == (100, 90, 1)
    assert alert.began_at == NOW
    assert alert.ended_at is None
    assert world.published.count(TOPIC_SHARE_ALERT) == 1
    # The minutes after it belong to the same alert.
    office.send(NOW + timedelta(minutes=20), office.web, TRIAGE, 50, 50)
    [alert] = office.look(NOW + timedelta(minutes=20))
    assert (alert.requests, alert.expensive) == (150, 140)
    assert world.published.count(TOPIC_SHARE_ALERT) == 1
    # By default it is only a message: the key has no limit.
    assert world.router.agents.key_rows()[0].expensive_per_hour is None
    # The share is back at the usual one. The alert waits until somebody says what it was.
    later = NOW + timedelta(hours=2)
    office.send(later, office.web, TRIAGE, 40, 2)
    [alert] = office.look(later)
    assert alert.ended_at == later
    assert (alert.requests, alert.expensive) == (190, 142)


def test_a_rise_in_all_requests_is_found_when_no_key_and_no_task_shows_it(
    world: World, office: Office
) -> None:
    for number in range(20):
        agent = world.add_agent(None, name=f"Sample: {number}")
        key = world.router.add_key(agent)[0].id
        office.send(NOW, key, f"sample-{number}", 10, 9)
    [alert] = office.look()
    assert (alert.scope, alert.scope_id) == (ShareScope.ALL, "")
    assert (alert.requests, alert.expensive) == (200, 180)


def test_a_new_task_can_be_marked_as_expected(world: World, office: Office) -> None:
    keys = [
        world.router.add_key(world.add_agent(None, name=f"Sample: {n}"))[0].id for n in range(6)
    ]
    for key in keys:
        office.send(NOW, key, "sample-new", 20, 20)
    [alert] = office.look()
    assert (alert.scope, alert.scope_id, alert.is_new) == (ShareScope.TASK, "sample-new", True)
    assert alert.usual_share == pytest.approx(0.05)
    world.router.share_alerts.expect(alert.id)
    [exception] = world.router.share_alerts.exceptions()
    assert (exception.id, exception.allowed_share) == (alert.id, 1.0)
    assert exception.decided_by == "Local user"
    # It goes on for days, and is no news any more: not for itself, and not in the total.
    for hour in range(1, 48):
        at = NOW + hour * HOUR
        for key in keys:
            office.send(at, key, "sample-new", 20, 20)
        office.send(at, office.web, TRIAGE, 20, 1)
        assert office.look(at) == []
    # Another rise is still found.
    office.send(at, office.web, TRIAGE, 100, 90)
    [other] = office.look(at)
    assert other.scope_id == office.web


def test_above_what_was_expected_there_is_a_new_alert(world: World, office: Office) -> None:
    office.send(NOW, office.web, TRIAGE, 200, 60)
    [alert] = office.look()
    world.router.share_alerts.expect(alert.id)
    [exception] = world.router.share_alerts.exceptions()
    assert exception.allowed_share == pytest.approx(0.35)
    later = NOW + 3 * HOUR
    office.send(later, office.web, TRIAGE, 200, 60)
    assert office.look(later) == []
    later += 3 * HOUR
    office.send(later, office.web, TRIAGE, 400, 380)
    [alert] = office.look(later)
    assert alert.scope_id == office.web
    assert alert.id != exception.id


def test_an_exception_can_be_taken_back(world: World, office: Office) -> None:
    office.send(NOW, office.web, TRIAGE, 100, 90)
    [alert] = office.look()
    world.router.share_alerts.expect(alert.id)
    world.router.share_alerts.expect(alert.id)
    later = NOW + 30 * HOUR
    office.send(later, office.web, TRIAGE, 100, 90)
    assert office.look(later) == []
    world.router.share_alerts.watch_again(alert.id)
    assert world.router.share_alerts.exceptions() == []
    with pytest.raises(ShareAlertError):
        world.router.share_alerts.watch_again(alert.id)
    office.send(later, office.web, TRIAGE, 10, 9)
    [again] = office.look(later)
    assert again.id != alert.id
    actions = [e.action for e in world.security.audit.entries if e.object_type == "share_alert"]
    assert actions == [
        "router.share_alert_found",
        "router.share_rise_expected",
        "router.share_watched_again",
        "router.share_alert_found",
    ]


def test_misuse_never_counts_as_usual(world: World, office: Office) -> None:
    office.send(NOW, office.web, TRIAGE, 100, 90)
    [alert] = office.look()
    world.router.share_alerts.call_misuse(alert.id)
    assert office.look() == []
    later = NOW + 3 * HOUR
    assert office.look(later) == [], "the old requests give no second alert"
    [done] = world.router.share_alerts.decided()
    assert (done.state, done.ended_at) == (ShareAlertState.MISUSE, later)
    later = NOW + 30 * HOUR
    office.send(later, office.web, TRIAGE, 100, 90)
    [again] = office.look(later)
    assert again.usual_share == pytest.approx(0.05)
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.actor) == ("router.share_alert_found", THE_APP)
    assert entry.category is AuditCategory.SECURITY


def test_an_alert_about_one_key_takes_over_from_one_about_all(world: World, office: Office) -> None:
    others = [
        world.router.add_key(world.add_agent(None, name=f"Sample: {n}"))[0].id for n in range(20)
    ]
    for number, key in enumerate(others):
        office.send(NOW, key, f"sample-{number}", 10, 9)
    [whole] = office.look()
    office.send(NOW, office.web, TRIAGE, 300, 290)
    one, same = office.look(NOW + timedelta(minutes=1))
    assert (one.scope_id, same.id) == (office.web, whole.id)
    assert (one.requests, same.requests) == (300, 200)


def test_without_enough_requests_nobody_is_told(world: World) -> None:
    key = world.router.add_key(world.add_agent(None))[0].id
    with world.database.session() as session:
        counts = Counter({(slot_of(NOW), key, TRIAGE, True): share_math.LEAST_BEFORE})
        world.router.share_watch.add(session, counts)
    world.router.share_watch.look()
    assert world.router.share_alerts.open_ones() == []
    assert world.router.share_watch.requests_seen() == share_math.LEAST_BEFORE


def test_old_counts_go(world: World, office: Office) -> None:
    world.now = NOW + timedelta(days=30)
    world.router.share_watch.forget_old()
    with world.database.session() as session:
        assert session.scalar(select(func.count()).select_from(ShareCountRow)) == 0


# What the log tells the watch


def counted(world: World) -> dict[tuple[str, str], tuple[int, int]]:
    with world.database.session() as session:
        rows = session.scalars(select(ShareCountRow)).all()
        return {(row.key_id, row.task): (row.requests, row.expensive) for row in rows}


def test_each_request_of_the_log_counts_once(world: World) -> None:
    agent = world.add_agent(None)
    old, _ = world.router.add_key(agent)
    new, _ = world.router.replace_key(old.id, overlap=HOUR)
    expensive = {"details": {"expensive": True}, "kind": "frontier"}
    items = [
        item(1, NOW, key_id=old.id, task=TRIAGE, **expensive),
        item(2, NOW, key_id=new.id, task=TRIAGE),
        item(3, NOW, key_id=new.id, task=TRIAGE, result=GatewayResult.CANCELLED, **expensive),
        item(4, NOW, key_id=new.id),
        item(5, NOW, key_id=new.id, task=TRIAGE, is_test=True, **expensive),
        item(6, NOW, key_id=new.id, task=TRIAGE, result=GatewayResult.REFUSED, target_id=None),
        item(7, NOW, key_id=None, result=GatewayResult.REFUSED, target_id=None),
    ]
    world.router.store("start-1", items)
    assert counted(world) == {(old.id, TRIAGE): (3, 2), (old.id, ""): (1, 0)}
    world.router.store("start-1", items)
    assert counted(world)[old.id, TRIAGE] == (3, 2)


def passage(number: int, key_id: str, digests: list[str], at: datetime = NOW) -> dict[str, Any]:
    found = {"id": digests[0], "digests": digests, "seen": 8, "of": 9}
    details = {"expensive": True, "repeated_passage": found}
    return item(number, at, key_id=key_id, task=TRIAGE, details=details, user_digest="ab" * 16)


def test_a_passage_that_repeats_gives_one_alert(world: World) -> None:
    key = world.router.add_key(world.add_agent(None))[0].id
    world.router.store("start-1", [passage(1, key, ["d1", "d2"]), passage(2, key, ["d2", "d3"])])
    # After a new start of the gateway, some other pieces of the same passage come first.
    world.router.store("start-2", [passage(1, key, ["d3", "d4"], NOW + timedelta(minutes=2))])
    [alert] = world.router.share_alerts.open_ones()
    assert (alert.kind, alert.scope, alert.scope_id) == (
        ShareAlertKind.PASSAGE,
        ShareScope.TASK,
        TRIAGE,
    )
    assert (alert.requests, alert.expensive) == (11, 10)
    assert alert.facts.looked_at == 3
    assert [(k.id, k.requests) for k in alert.facts.keys] == [(key, 3)]
    assert [(u.id, u.requests) for u in alert.facts.users] == [("ab" * 16, 3)]
    with world.database.session() as session:
        details = [json.loads(d) for d in session.scalars(select(DecisionRow.details))]
    assert {d["repeated_passage"] for d in details} == {"d1", "d2", "d3"}
    entry = world.router.list_decisions().items[0]
    assert entry.details["repeated_passage"] == "d3"

    world.now = NOW + 2 * HOUR
    world.router.share_watch.look()
    [alert] = world.router.share_alerts.open_ones()
    assert alert.ended_at == NOW + timedelta(minutes=2)

    # Expected: the gateway hears of it, and tells nobody any more.
    settings = world.router.snapshot().bundle.settings
    assert settings.expected_passages == frozenset()
    world.router.share_alerts.expect(alert.id)
    settings = world.router.snapshot().bundle.settings
    assert settings.expected_passages == {"d1", "d2", "d3", "d4"}
    world.router.store("start-2", [passage(2, key, ["d4"])])
    assert world.router.share_alerts.open_ones() == []
    world.router.share_alerts.watch_again(alert.id)
    assert world.router.snapshot().bundle.settings.expected_passages == frozenset()


def test_a_passage_that_comes_back_after_misuse_is_a_new_alert(world: World) -> None:
    key = world.router.add_key(world.add_agent(None))[0].id
    world.router.store("start-1", [passage(1, key, ["d1"])])
    [alert] = world.router.share_alerts.open_ones()
    world.router.share_alerts.call_misuse(alert.id)
    world.router.store("start-1", [passage(2, key, ["d1"], NOW + HOUR)])
    assert world.router.share_alerts.open_ones() == []
    world.router.store("start-1", [passage(3, key, ["d1"], NOW + timedelta(days=3))])
    assert [a.id != alert.id for a in world.router.share_alerts.open_ones()] == [True]


def test_an_alert_says_what_can_be_the_cause(world: World, office: Office) -> None:
    strong = world.add_model(name="Sample: Strong", kind=ModelKind.FRONTIER)
    items = [
        item(
            n,
            NOW,
            key_id=office.web,
            task=TRIAGE,
            target_id=strong,
            result=GatewayResult.ANSWERED_BY_FALLBACK if n <= 40 else GatewayResult.ANSWERED,
            details={"expensive": True},
            user_digest=f"{n % 2:032x}",
        )
        for n in range(1, 61)
    ]
    world.router.store("start-1", items)
    [alert] = office.look()
    facts = alert.facts
    assert (facts.looked_at, facts.fallbacks, facts.hard_cases) == (60, 40, 0)
    assert [t.id for t in facts.tasks] == [TRIAGE]
    assert [u.requests for u in facts.users] == [30, 30]
    assert facts.policy_number is None and facts.move is None


# The limit of a key


def test_a_key_can_have_a_limit_for_expensive_models(world: World) -> None:
    agent = world.add_agent(None)
    info, _ = world.router.add_key(agent, KeyValues(expensive_per_hour=20))
    assert info.expensive_per_hour == 20
    [key] = world.router.snapshot().bundle.settings.keys
    assert key.expensive_per_hour == 20
    new, _ = world.router.replace_key(info.id, overlap=HOUR)
    assert new.expensive_per_hour == 20
    changed = world.router.change_key(new.id, KeyValues())
    assert changed.expensive_per_hour is None
    with pytest.raises(AgentNotAllowedError):
        world.router.change_key(new.id, KeyValues(expensive_per_hour=0))


def test_an_unknown_alert_cannot_be_decided(world: World) -> None:
    with pytest.raises(RouterNotFoundError):
        world.router.share_alerts.expect("sample-none")

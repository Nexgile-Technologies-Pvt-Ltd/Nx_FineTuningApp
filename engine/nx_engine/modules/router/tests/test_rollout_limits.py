"""Limits for a move in steps, with a fault planted in each value. All traffic is made up:
every minute some requests come, the ledger and the judge do their work, and the app looks."""

from __future__ import annotations

import random
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update

from nx_engine.contracts.cost import BudgetScope
from nx_engine.contracts.evaluation import LiveScore
from nx_engine.contracts.llm import CancelToken
from nx_engine.contracts.pricing import PICOS_PER_MICRO, Money
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.router import (
    RolloutConflictError,
    RolloutState,
    RolloutStep,
)
from nx_engine.contracts.security import THE_APP
from nx_engine.core.types import Money as MoneyView
from nx_engine.fakes.pricing import SAMPLE_UNPRICED
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, PASSED_VERSION_ID
from nx_engine.modules.router.agents import AgentValues
from nx_engine.modules.router.models import DecisionRow, RolloutRequestRow
from nx_engine.modules.router.policy import RoutingTask
from nx_engine.modules.router.rollout_api import (
    NewRollout,
    RolloutLimitValues,
    list_rollouts,
    mark_rollout_alert_seen,
    propose_rollout_limits,
    start_rollout,
)
from nx_engine.modules.router.rollout_limits import (
    LimitAction,
    LimitKind,
    LimitState,
    RolloutLimit,
    Seen,
    read,
)
from nx_engine.modules.router.rollout_store import Move
from nx_engine.modules.router.rollout_watch import RolloutWatch, WatchedLimit, scoring_job
from nx_engine.modules.router.scoring import Scoring
from nx_engine.modules.router.service import RouterService

from .support import World
from .test_log import decision, item
from .test_policy import CLAIMS, CLAIMS_LINE, FRAUD, activate, policy, rule
from .test_rollouts import NOW
from .test_rollouts import agent as agent
from .test_rollouts import usual as usual

pytestmark = pytest.mark.usefixtures("agent")

QUALITY, ERRORS, TIME, COST = LimitKind
HOLD, STEP_BACK, TO_START = LimitAction
STEPS = (
    RolloutStep(percent=10, min_minutes=10, min_requests=20),
    RolloutStep(percent=50, min_minutes=10, min_requests=20),
    RolloutStep(percent=100),
)
CENT = 10_000


def limit(kind: LimitKind, action: LimitAction = HOLD, **values: Any) -> RolloutLimit:
    """At least 80% good answers, 10% errors, 2 seconds and 2 cents."""
    threshold = {QUALITY: 0.8, ERRORS: 0.1, TIME: 2_000.0, COST: 2 * CENT * PICOS_PER_MICRO}
    fields: dict[str, Any] = {"min_requests": 20, "minutes": 10}
    if kind is QUALITY:
        fields |= {"sample_percent": 100, "budget": Money(5_000_000, "USD")}
    if kind is COST:
        fields |= {"currency": "USD"}
    return RolloutLimit(kind=kind, action=action, threshold=threshold[kind], **(fields | values))


ALL = tuple(limit(kind) for kind in LimitKind)


@dataclass(frozen=True)
class Health:
    """How the new model does. One request in ``error_every`` gets no answer."""

    error_every: int = 0
    bad_every: int = 10
    total_ms: float = 900.0
    cost_micros: int | None = CENT
    sample: str | None = "kept"
    is_scored: bool = True


WELL = Health()
FAULTS = {
    QUALITY: replace(WELL, bad_every=2),
    ERRORS: replace(WELL, error_every=4),
    TIME: replace(WELL, total_ms=9_000.0),
    COST: replace(WELL, cost_micros=5 * CENT),
}


class Traffic:
    def __init__(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world, self.router, self.number = world, world.router, 0
        self.log_problem: str | None = None
        monkeypatch.setattr(world.router.rollouts, "log_problem", lambda: self.log_problem)

    def start(self, *limits: RolloutLimit, at: int = 0, **values: Any) -> str:
        """``at`` is the step to begin with. A person takes the steps before it."""
        fields: dict[str, Any] = {"reason": "Sample: made up.", "steps": STEPS, "limits": limits}
        move = self.router.rollouts.start(CLAIMS, PASSED_VERSION_ID, **(fields | values))
        for _ in range(at):
            move = self.router.rollouts.next_step(move.id, reason="Sample: a person is sure.")
        self.id = move.id
        return move.id

    @property
    def move(self) -> Move:
        return self.router.rollout_store.get(self.id)

    def limit(self, kind: LimitKind) -> WatchedLimit:
        return next(one for one in self.move.limits if one.limit.kind is kind)

    def run(self, minutes: int, health: Health = WELL, per_minute: int = 5) -> list[Move]:
        """Returns the move after each change that the app made by itself."""
        found, before = [], self.move
        for _ in range(minutes):
            if not before.is_active:
                break
            assert self.world.now is not None
            self.world.now += timedelta(minutes=1)
            self.requests(health, per_minute)
            self.router.rollouts.look_after()
            now = self.move
            if (now.state, now.now.number) != (before.state, before.now.number):
                found.append(now)
            before = now
        return found

    def fault(self, health: Health, minutes: int = 60) -> Move:
        """Until the app does something."""
        for _ in range(minutes):
            if found := self.run(1, health):
                return found[0]
        raise AssertionError(f"The app did nothing in {minutes} minutes.")

    def requests(self, health: Health, count: int) -> None:
        entries: list[dict[str, Any]] = []
        scores: dict[str, bool | None] = {}
        assert self.world.now is not None
        for _ in range(count):
            self.number += 1
            fails = bool(health.error_every) and self.number % health.error_every == 0
            entry = item(
                self.number,
                self.world.now,
                task=CLAIMS,
                target_id=LIVE_VERSION_ID if fails else PASSED_VERSION_ID,
                result="answered_by_fallback" if fails else "answered",
                rollout_id=self.id,
                rollout_step=self.move.now.number,
                rollout_new=True,
                total_ms=health.total_ms,
                details={"sample": health.sample} if health.sample and not fails else {},
            )
            entries.append(entry)
            if health.sample == "kept" and not fails:
                was_good = self.number % health.bad_every != 0
                scores[entry["id"]] = was_good if health.is_scored else None
        self.router.store("start-1", entries)
        if health.cost_micros is not None:
            with self.world.database.session() as session:
                costs = {"cost_micros": health.cost_micros, "cost_picos": 0, "currency": "USD"}
                ids = [entry["id"] for entry in entries]
                session.execute(update(DecisionRow).where(DecisionRow.id.in_(ids)).values(costs))
        for request_id, is_good in scores.items():
            RolloutWatch(self.router._parts).scored(request_id, is_good)

    def records(self, action: str) -> list[Any]:
        found = [e for e in self.world.security.audit.entries if e.action == action]
        return [e for e in found if e.actor == THE_APP]


@pytest.fixture
def traffic(world: World, monkeypatch: pytest.MonkeyPatch) -> Traffic:
    return Traffic(world, monkeypatch)


# A fault in each of the four values leads to the action that was set


WORDS = {
    QUALITY: ("Quality: ", "The limit is 80%."),
    ERRORS: ("Errors: ", "The limit is 10%."),
    TIME: ("Time: 95% of", "within 9.00 s. The limit is 2.00 s."),
    COST: ("Cost: ", "The limit is 0.020000 USD."),
}


@pytest.mark.parametrize("action", LimitAction)
@pytest.mark.parametrize("kind", LimitKind)
def test_a_planted_fault_leads_to_the_action_that_was_set(
    world: World, traffic: Traffic, kind: LimitKind, action: LimitAction
) -> None:
    """All four values have a limit, and only the right one acts."""
    chosen = [limit(k, action if k is kind else HOLD) for k in LimitKind]
    traffic.start(*chosen, at=1)
    assert traffic.run(60) == []
    assert {one.state for one in traffic.move.limits} == {LimitState.KEPT}

    began = world.now
    after = traffic.fault(FAULTS[kind])
    assert (after.state, after.percent) == {
        HOLD: (RolloutState.HELD, 50),
        STEP_BACK: (RolloutState.HELD, 10),
        TO_START: (RolloutState.TAKEN_BACK, 0),
    }[action]
    # It names the value, the limit and the time, for people and in the activity log.
    assert all(words in after.state_reason for words in WORDS[kind])
    assert after.alert == after.state_reason
    assert "It has been like this since" in after.alert and "UTC the app " in after.alert
    name = {HOLD: "router.move_held", STEP_BACK: "router.move_step", TO_START: None}[action]
    [record] = traffic.records(name or "router.move_taken_back")
    assert record.details["limit"] == kind and record.details["action"] == action
    assert record.details["limit_value"] == f"{limit(kind).threshold:g}"
    assert record.details["measured_value"] is not None
    assert str(record.details["over_since"]) > began.isoformat() if began else False
    status, percent = _status(world)
    assert (status, percent) == {
        HOLD: (VersionStatus.CANARY, 50),
        STEP_BACK: (VersionStatus.CANARY, 10),
        TO_START: (VersionStatus.CANDIDATE, 0),
    }[action]


def _status(world: World) -> tuple[VersionStatus, int]:
    version = world.registry.get(PASSED_VERSION_ID)
    return version.status, version.traffic_percent


def test_all_other_values_are_no_reason(traffic: Traffic) -> None:
    """A move without limits only holds after errors in a row, as before."""
    traffic.start(at=1)
    worst = Health(error_every=3, bad_every=1, total_ms=60_000, cost_micros=100 * CENT)
    assert traffic.run(120, worst) == []
    assert traffic.move.limits == ()


def test_the_strongest_action_counts_when_two_limits_are_passed_at_once(traffic: Traffic) -> None:
    traffic.start(limit(QUALITY, HOLD), limit(TIME, TO_START), limit(COST, STEP_BACK), at=1)
    worse = Health(bad_every=2, total_ms=9_000, cost_micros=5 * CENT)
    after = traffic.fault(worse)
    assert after.state is RolloutState.TAKEN_BACK
    assert after.state_reason.startswith("Time: ")
    assert "also looked at the limit for the cost and the quality" in after.state_reason


# A short peak


@pytest.mark.parametrize("kind", LimitKind)
def test_a_short_peak_is_no_reason(traffic: Traffic, kind: LimitKind) -> None:
    traffic.start(limit(kind, TO_START), at=1)
    traffic.run(30)
    seen = set()
    for _ in range(3):
        assert traffic.run(4, FAULTS[kind]) == []
        seen.add(traffic.limit(kind).state)
        assert traffic.run(30) == []
        assert traffic.limit(kind).state is LimitState.KEPT
        assert traffic.limit(kind).over_since is None
    assert seen == {LimitState.OVER}


def test_a_peak_before_a_quiet_time_is_no_reason_either(traffic: Traffic) -> None:
    """The bad requests are still the newest ones hours later. Nothing new speaks against the
    model, so the app waits for more."""
    traffic.start(limit(ERRORS, TO_START), at=1)
    traffic.run(5, FAULTS[ERRORS])
    assert traffic.limit(ERRORS).state is LimitState.OVER
    assert traffic.run(100, per_minute=0) == []
    # The fault is still there with the next requests.
    after = traffic.fault(FAULTS[ERRORS], minutes=2)
    assert after.state is RolloutState.TAKEN_BACK


def test_without_a_time_it_acts_at_once(traffic: Traffic) -> None:
    traffic.start(limit(ERRORS, TO_START, minutes=0), at=1)
    after = traffic.fault(FAULTS[ERRORS])
    assert after.state is RolloutState.TAKEN_BACK
    assert "It has been like this" not in after.state_reason


def test_a_restart_of_the_app_does_not_start_the_time_again(
    world: World, traffic: Traffic, monkeypatch: pytest.MonkeyPatch
) -> None:
    traffic.start(limit(TIME, TO_START), at=1)
    traffic.run(10, FAULTS[TIME])
    since = traffic.limit(TIME).over_since
    second: RouterService = world.service()
    traffic.router = second
    after = traffic.fault(FAULTS[TIME])
    assert after.state is RolloutState.TAKEN_BACK
    assert since is not None and f"since {since:%Y-%m-%d %H:%M} UTC" in after.state_reason


# The next step without a person


def test_the_app_goes_on_when_every_limit_was_measured_and_kept(
    world: World, traffic: Traffic
) -> None:
    traffic.start(*ALL, goes_on_alone=True)
    first, last = traffic.run(200)
    assert (first.percent, first.state, first.now.author) == (
        50,
        RolloutState.RUNNING,
        THE_APP.name,
    )
    assert "the limits for the quality, the errors, the time and the cost." in first.now.reason
    assert last.steps[-1].percent == 100
    # Nobody has to look at a good step.
    assert first.alert is None
    steps = traffic.records("router.move_step")
    assert [e.details["percent"] for e in steps] == [50, 100]
    assert "errors=0 limit=0.1" in steps[0].details["measured"]


def test_a_person_takes_the_steps_when_nobody_chose_otherwise(traffic: Traffic) -> None:
    traffic.start(*ALL)
    assert traffic.run(60) == []
    assert traffic.router.rollouts.why_not_yet(traffic.move) is None


@pytest.mark.parametrize(
    ("limits", "per_minute", "minutes"),
    [
        ([limit(ERRORS, min_requests=500)], 2, 90),
        ([limit(ERRORS), limit(COST, min_requests=500)], 2, 90),
        ([limit(ERRORS)], 0, 200),
    ],
)
def test_too_few_requests_never_lead_to_a_step(
    traffic: Traffic, limits: list[RolloutLimit], per_minute: int, minutes: int
) -> None:
    """The plan itself has all it asks for, except in the last case."""
    traffic.start(*limits, goes_on_alone=True)
    assert traffic.run(minutes, per_minute=per_minute) == []
    assert LimitState.TOO_FEW in {one.state for one in traffic.move.limits}
    why = traffic.router.rollouts.why_not_yet(traffic.move)
    assert why is not None and "more requests" in why.detail


def test_too_few_scores_do_not_count_as_good_ones(traffic: Traffic) -> None:
    """Only one answer in the sample: there are many requests, and one score."""
    traffic.start(limit(ERRORS), limit(QUALITY), goes_on_alone=True)
    traffic.run(1, per_minute=1)
    assert traffic.run(60, replace(WELL, sample=None)) == []
    why = traffic.router.rollouts.why_not_yet(traffic.move)
    assert why is not None and why.detail == "This step still needs 19 more scored answers."


def test_no_step_while_a_value_is_over_its_limit(traffic: Traffic) -> None:
    """It is over for one minute only, and still the app does not go on now."""
    traffic.start(limit(ERRORS, minutes=60), goes_on_alone=True)
    traffic.run(5)
    assert traffic.run(20, FAULTS[ERRORS]) == []
    why = traffic.router.rollouts.why_not_yet(traffic.move)
    assert why is not None and why.detail == "The share of errors is over its limit now."
    with pytest.raises(RolloutConflictError, match="over its limit"):
        traffic.router.rollouts.next_step(traffic.id)


def test_no_step_while_nobody_knows_how_the_requests_go(traffic: Traffic) -> None:
    traffic.start(limit(ERRORS), goes_on_alone=True)
    traffic.log_problem = "The gateway does not answer."
    assert traffic.run(60) == []
    traffic.log_problem = None
    assert traffic.run(1)[0].percent == 50


def test_ordinary_noise_does_not_stop_a_good_model(traffic: Traffic) -> None:
    """2% errors by chance, in 400 requests, with a limit of 10%."""
    traffic.start(limit(ERRORS, TO_START), at=1)
    chance = random.Random(180)
    for _ in range(400):
        assert traffic.world.now is not None
        health = Health(error_every=1) if chance.random() < 0.02 else WELL
        assert traffic.run(1, health, per_minute=1) == []


# A value that nobody can measure


@pytest.mark.parametrize(
    ("kind", "health", "words"),
    [
        (COST, replace(WELL, cost_micros=None), "Nobody knows what the requests cost"),
        (QUALITY, replace(WELL, sample="no_text"), "Nobody knows how good the answers are"),
        (QUALITY, replace(WELL, is_scored=False), "Nobody knows how good the answers are"),
    ],
)
@pytest.mark.parametrize("minutes_before", [0, 5])
def test_a_missing_value_holds_the_step(
    traffic: Traffic, kind: LimitKind, health: Health, words: str, minutes_before: int
) -> None:
    """Also when it was there at first, for example until the money for the scores was gone."""
    traffic.start(limit(kind, TO_START), limit(ERRORS), goes_on_alone=True)
    traffic.run(minutes_before)
    after = traffic.fault(health)
    assert (after.state, after.percent) == (RolloutState.HELD, 10)
    assert after.state_reason.startswith(words)
    assert "the app put this step on hold" in (after.alert or "")
    assert traffic.limit(kind).state is LimitState.NOT_MEASURED


def test_a_cost_in_another_currency_is_not_known(world: World, traffic: Traffic) -> None:
    traffic.start(limit(COST, TO_START, currency="EUR"))
    after = traffic.fault(WELL)
    assert after.state is RolloutState.HELD
    assert after.state_reason.startswith("Nobody knows what the requests cost")


def test_a_value_may_come_a_little_later() -> None:
    """The ledger and the judge need a moment. That is no missing value."""
    seen = [Seen(NOW - timedelta(minutes=m), None) for m in range(4)]
    assert read(limit(COST, min_requests=4), seen, NOW).state is LimitState.TOO_FEW
    later = NOW + timedelta(minutes=10)
    assert read(limit(COST, min_requests=4), seen, later).state is LimitState.NOT_MEASURED


def test_the_cost_has_the_answer_that_nobody_got(world: World, traffic: Traffic) -> None:
    """A hard case that went on to a stronger model costs both answers."""
    traffic.start(limit(COST))
    first: dict[str, Any] = {"target_id": PASSED_VERSION_ID, "usage_estimated": False}
    first |= dict.fromkeys(("version_id", "line_id", "endpoint_id", "kind", "price_id"))
    first |= {"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1, "total_ms": 5.0}
    hard = {"outcome": "passed_up", "first": first}
    entry = item(
        1,
        NOW,
        task=CLAIMS,
        target_id="stronger",
        rollout_id=traffic.id,
        rollout_step=1,
        rollout_new=True,
        details={"hard_case": hard},
    )
    world.router.store("start-1", [entry])
    with world.database.session() as session:
        for number, row in enumerate(session.scalars(select(DecisionRow)), 1):
            row.cost_micros, row.cost_picos, row.currency = number * CENT, 0, "USD"
    traffic.router.rollouts.look_after()
    assert traffic.limit(COST).value == 3 * CENT * PICOS_PER_MICRO


# The way back


def test_one_step_back_from_the_first_step_is_the_start(traffic: Traffic) -> None:
    traffic.start(limit(ERRORS, STEP_BACK))
    after = traffic.fault(FAULTS[ERRORS])
    assert after.state is RolloutState.TAKEN_BACK
    assert "gave the whole task back to" in after.state_reason


def test_after_a_step_back_only_a_person_goes_on(world: World, traffic: Traffic) -> None:
    traffic.start(limit(ERRORS, STEP_BACK), goes_on_alone=True, at=1)
    after = traffic.fault(FAULTS[ERRORS])
    assert (after.state, after.percent, after.now.position) == (RolloutState.HELD, 10, 0)
    assert [step.percent for step in after.steps] == [10, 50, 10]
    # The screen shows this step from its new start, and the larger one as a later one again.
    [view] = list_rollouts(world.router)
    assert [step.state for step in view.steps] == ["now", "later", "later"]
    assert (view.steps[0].requests, view.steps[0].reason) == (0, after.state_reason)
    # What was measured with the larger share does not count here.
    assert (after.limits[0].state, after.limits[0].measured) == (LimitState.TOO_FEW, 0)
    assert traffic.run(60) == []
    with pytest.raises(RolloutConflictError, match="on hold"):
        traffic.router.rollouts.next_step(traffic.id)
    again = traffic.router.rollouts.next_step(traffic.id, reason="Sample: it was the network.")
    assert (again.percent, again.state) == (50, RolloutState.RUNNING)
    # The fault is still there, in both steps.
    assert [m.percent for m in traffic.run(200, FAULTS[ERRORS])] == [10, 0]


def test_a_jump_goes_back_to_where_it_came_from(traffic: Traffic) -> None:
    steps = (*STEPS[:2], RolloutStep(percent=80), RolloutStep(percent=100))
    traffic.start(limit(ERRORS, STEP_BACK), steps=steps)
    traffic.router.rollouts.next_step(traffic.id, reason="Sample: a jump.", percent=80)
    after = traffic.fault(FAULTS[ERRORS])
    assert after.percent == 10


def test_a_step_on_hold_still_goes_back(traffic: Traffic) -> None:
    """A hold keeps the share, so the requests still get the worse answers."""
    traffic.start(limit(COST, HOLD), limit(ERRORS, TO_START), at=1)
    held = traffic.fault(FAULTS[COST])
    assert held.state is RolloutState.HELD
    assert traffic.run(60, FAULTS[COST]) == [], "It is on hold already"
    assert len(traffic.records("router.move_held")) == 1
    after = traffic.fault(replace(FAULTS[COST], error_every=4))
    assert after.state is RolloutState.TAKEN_BACK


def test_the_fallback_answers_when_the_old_version_is_gone(
    world: World, traffic: Traffic, usual: str
) -> None:
    traffic.start(limit(ERRORS, TO_START), at=1)
    traffic.run(10)
    del world.serving.lines[CLAIMS_LINE_ID]
    after = traffic.fault(FAULTS[ERRORS])
    assert after.state is RolloutState.TAKEN_BACK
    assert after.alert is not None and "cannot answer any more" in after.alert
    assert "The gateway asks “Sample: Frontier” instead." in after.alert


def test_the_new_version_stays_when_nobody_else_is_left(world: World, traffic: Traffic) -> None:
    """Going back would stop the task. A bad answer is for a person to judge."""
    for row in world.router.agents.rows():
        world.router.change_agent(row.id, AgentValues(name=row.name, model=CLAIMS_LINE))
    traffic.start(limit(ERRORS, TO_START), at=1)
    traffic.run(10)
    del world.serving.lines[CLAIMS_LINE_ID]
    after = traffic.fault(FAULTS[ERRORS])
    assert (after.state, after.percent) == (RolloutState.HELD, 50)
    assert after.alert is not None and "No other model may get this task." in after.alert


def test_an_alert_stays_until_somebody_has_seen_it(world: World, traffic: Traffic) -> None:
    traffic.start(limit(ERRORS), at=1)
    traffic.run(30, FAULTS[ERRORS])
    assert traffic.move.alert == traffic.move.state_reason
    assert traffic.move.alert_at is not None
    # Who tells people about alerts gets the ID and the state, and never a text.
    alerts = [event for event in world.events if "alert" in event]
    assert alerts == [{"rollout_id": traffic.id, "alert": "held"}]
    seen = traffic.router.rollouts.alert_seen(traffic.id)
    assert (seen.alert, seen.alert_at, seen.state) == (None, None, RolloutState.HELD)
    assert "router.move_alert_seen" in [e.action for e in world.security.audit.entries]


def test_the_requests_go_when_the_move_is_over(world: World, traffic: Traffic) -> None:
    traffic.start(*ALL, at=1)
    traffic.run(10)

    def kept() -> int:
        with world.database.read_session() as session:
            return session.scalar(select(func.count()).select_from(RolloutRequestRow)) or 0

    assert kept() == 50
    traffic.router.rollouts.take_back(traffic.id, reason="Sample: enough.")
    assert kept() == 0
    # The last values stay for whoever reads about this move later.
    assert {one.state for one in traffic.move.limits} == {LimitState.KEPT}
    traffic.requests(WELL, 3)
    assert kept() == 0


# What a person chooses


@pytest.mark.parametrize(
    ("wrong", "message"),
    [
        ([limit(ERRORS), limit(ERRORS)], "one limit only"),
        ([limit(ERRORS, min_requests=0)], "1 to 1,000 requests"),
        ([limit(ERRORS, minutes=-1)], "0 to 1,440 minutes"),
        ([limit(QUALITY, sample_percent=0)], "get a score"),
        ([limit(QUALITY, budget=None)], "The scores cost money"),
        ([limit(COST, currency=None)], "above zero"),
        ([replace(limit(ERRORS), threshold=1.0)], "0% to 99%"),
        ([replace(limit(TIME), threshold=0.0)], "above zero"),
        ([replace(limit(QUALITY), threshold=0.0)], "above 0%"),
    ],
)
def test_a_limit_that_makes_no_sense_is_refused(
    world: World, traffic: Traffic, wrong: Sequence[RolloutLimit], message: str
) -> None:
    with pytest.raises(RolloutConflictError, match=message):
        traffic.start(*wrong)
    assert world.router.list_rollouts() == []


def test_the_app_goes_on_alone_only_with_a_limit(traffic: Traffic) -> None:
    with pytest.raises(RolloutConflictError, match="without a limit"):
        traffic.start(goes_on_alone=True)


def test_a_limit_for_the_cost_needs_a_price(world: World, traffic: Traffic) -> None:
    unpriced = world.add_model(name="Sample: No price", model_id=SAMPLE_UNPRICED)
    new = world.router.rollouts.model_of(unpriced)
    target = world.router.routing.may_get(new, CLAIMS)
    with pytest.raises(RolloutConflictError, match="Nobody knows what"):
        world.router.rollouts._prepare_limit(limit(COST), "move", CLAIMS, target)


def test_the_quality_needs_a_judge(world: World, traffic: Traffic) -> None:
    activate(
        world,
        policy(
            rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,)),
            tasks=(RoutingTask(name=CLAIMS), RoutingTask(name=FRAUD)),
        ),
    )
    with pytest.raises(RolloutConflictError, match="The quality cannot be measured"):
        world.router.rollouts._prepare_limit(
            limit(QUALITY), "move", CLAIMS, world.router.routing.may_get(CLAIMS_LINE, CLAIMS)
        )


# The scores


def test_a_score_costs_money_of_the_move_and_leaves_no_text(
    world: World, traffic: Traffic, monkeypatch: pytest.MonkeyPatch
) -> None:
    traffic.start(limit(QUALITY, min_requests=4))
    [found] = world.cost.budgets(BudgetScope.JOB, scoring_job(traffic.id))
    assert found[0].limit == Money(5_000_000, "USD")
    assert world.router.snapshot().bundle.settings.moves[0].sample_percent == 100
    asked: list[dict[str, Any]] = []

    def judge(line_id: str, messages: Any, answers: Any, **values: Any) -> tuple[LiveScore, ...]:
        asked.append({"line_id": line_id, "answers": answers} | values)
        return (LiveScore(is_good=len(asked) != 1, reason="MARKER9J"),)

    monkeypatch.setattr(world.evaluation, "score_live_answers", judge)
    traffic.requests(replace(WELL, is_scored=False), 0)
    entries = [
        item(n, NOW, task=CLAIMS, target_id=PASSED_VERSION_ID, rollout_id=traffic.id)
        | {"rollout_step": 1, "rollout_new": True, "details": {"sample": "kept"}}
        for n in range(1, 5)
    ]
    world.router.store("start-1", entries)
    texts = [
        {
            "id": entry["id"],
            "rollout_id": traffic.id,
            "shadow_id": None,
            "messages": [{"role": "user", "content": "MARKER9Q"}],
            "real": "MARKER9R",
            "shadow": None,
            "local_only": True,
        }
        for entry in entries
    ]

    def take(most: int) -> list[dict[str, Any]]:
        taken, texts[:] = texts[:most], texts[most:]
        return taken

    router = world.router
    monkeypatch.setattr("nx_engine.modules.router.scoring.AT_ONCE", 1)
    scoring = Scoring(
        router._parts,
        router.shadow_store,
        RolloutWatch(router._parts),
        router.rollouts.line_of,
        take,
    )
    scoring.work(threading.Event(), CancelToken())
    router.rollouts.look_after()
    assert traffic.limit(QUALITY).value == 0.75
    assert asked[0]["answers"] == ("MARKER9R",) and asked[0]["local_only"] is True
    assert {one["job_id"] for one in asked} == {scoring_job(traffic.id)}
    assert "MARKER9" not in world.stored()


# The API


def test_the_api_takes_limits_and_shows_what_was_measured(world: World, traffic: Traffic) -> None:
    money = MoneyView(amount_micros=2 * CENT, currency="USD")
    least: dict[str, Any] = {"action": HOLD, "min_requests": 20, "minutes": 10}
    wanted = [
        RolloutLimitValues(kind=COST, cost=money, **least),
        RolloutLimitValues(kind=QUALITY, percent=80, sample_percent=50, budget=money, **least),
        RolloutLimitValues(kind=ERRORS, percent=0, **least),
        RolloutLimitValues(kind=TIME, milliseconds=2_000, **least),
    ]
    body = NewRollout(
        task=CLAIMS,
        to_target_id=PASSED_VERSION_ID,
        reason="Sample: made up.",
        limits=wanted,
        goes_on_alone=True,
    )
    view = start_rollout(body, world.router)
    assert [one.kind for one in view.limits] == list(LimitKind)
    asked = {one.kind: one.model_dump() for one in wanted}
    for one in view.limits:
        assert one.model_dump(include=set(asked[one.kind])) == asked[one.kind]
    assert view.goes_on_alone is True and view.alert is None

    traffic.id = view.id
    traffic.run(9)
    [view] = list_rollouts(world.router)
    quality, errors, times, cost = view.limits
    assert (quality.measured_percent, quality.spent) == (
        90,
        MoneyView(amount_micros=0, currency="USD"),
    )
    assert (errors.measured_percent, errors.state, errors.measured_requests) == (0, "kept", 20)
    assert times.measured_milliseconds == 900
    assert cost.measured_cost == MoneyView(amount_micros=CENT, currency="USD")
    traffic.run(30, FAULTS[ERRORS])
    [view] = list_rollouts(world.router)
    assert view.state == "held" and view.alert is not None and view.alert_at is not None
    assert mark_rollout_alert_seen(view.id, world.router).alert is None


@pytest.mark.parametrize("kind", LimitKind)
def test_the_api_refuses_a_limit_without_its_value(world: World, kind: LimitKind) -> None:
    nothing = RolloutLimitValues(kind=kind, action=HOLD, min_requests=20, minutes=10)
    body = NewRollout(
        task=CLAIMS, to_target_id=PASSED_VERSION_ID, reason="Sample.", limits=[nothing]
    )
    with pytest.raises(RolloutConflictError):
        start_rollout(body, world.router)


def test_proposed_limits_come_from_what_the_old_model_did(world: World, traffic: Traffic) -> None:
    """20 requests: one failed, and the slowest answers took four seconds."""
    failed = decision(LIVE_VERSION_ID)
    failed["candidates"][0]["verdict"] = "failed"
    old = {"task": CLAIMS, "target_id": LIVE_VERSION_ID, "decision": decision(LIVE_VERSION_ID)}
    entries = [item(n, NOW, **old, total_ms=1_000.0 if n < 17 else 4_000.0) for n in range(1, 20)]
    entries.append(item(20, NOW, task=CLAIMS, target_id="usual", decision=failed))
    entries.append(item(21, NOW, task=FRAUD, target_id=LIVE_VERSION_ID, total_ms=1.0))
    world.router.store("start-1", entries)
    with world.database.session() as session:
        costs = {"cost_micros": CENT, "cost_picos": 0, "currency": "USD"}
        session.execute(update(DecisionRow).values(costs))
    found = propose_rollout_limits(CLAIMS, PASSED_VERSION_ID, world.router)
    assert found.old is not None
    assert (found.old.requests, found.old.error_percent, found.old.p95_ms) == (20, 5, 4_000)
    quality, errors, times, cost = found.limits
    assert (quality.percent, errors.percent, times.milliseconds) == (80, 10, 6_000)
    assert cost.cost == MoneyView(amount_micros=CENT * 3 // 2, currency="USD")
    assert (found.scoring_problem, found.cost_problem, found.cost_currency) == (None, None, None)


def test_with_few_requests_the_old_model_says_nothing(world: World) -> None:
    found = propose_rollout_limits(CLAIMS, PASSED_VERSION_ID, world.router)
    assert found.old is not None and (found.old.requests, found.old.p95_ms) == (0, None)
    _, errors, times, cost = found.limits
    assert (errors.percent, times.milliseconds) == (5, 30_000)
    assert cost.cost == MoneyView(amount_micros=0, currency="USD")
    unpriced = world.add_model(name="Sample: No price", model_id=SAMPLE_UNPRICED)
    found = propose_rollout_limits(CLAIMS, unpriced, world.router)
    assert found.cost_problem == "Nobody knows what “Sample: No price” costs."


def test_several_old_models_have_no_figures_until_one_is_chosen(world: World, usual: str) -> None:
    """The figures of any other model would only mislead."""
    other = world.add_model(name="Sample: Other")
    world.add_agent(other)
    activate(world, policy())  # Each agent has its usual model.
    assert propose_rollout_limits(CLAIMS, PASSED_VERSION_ID, world.router).old is None
    for target_id, name in ((usual, "Sample: Frontier"), (other, "Sample: Other")):
        found = propose_rollout_limits(CLAIMS, PASSED_VERSION_ID, world.router, target_id)
        assert found.old is not None and found.old.name == name

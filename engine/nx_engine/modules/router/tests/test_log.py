"""The decision log in the workspace: its order, its gaps, its sums and its filters."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from nx_gateway.ids import new_id
from nx_gateway.log import Entry
from nx_gateway.log import Result as GatewayResult
from sqlalchemy import func, select

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import (
    DecisionFilter,
    Result,
    RouterNotFoundError,
    UsageGroup,
)
from nx_engine.contracts.security import AuditCategory, AuditResult
from nx_engine.contracts.serving import RequestOutcome
from nx_engine.modules.router.log_history import DEFAULT_DAYS, LogDaysError
from nx_engine.modules.router.log_queries import KeyUse
from nx_engine.modules.router.models import DecisionRow, ExplanationRow, LogHourRow

from .support import World

NOW = datetime(2026, 12, 25, 10, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def ready(world: World) -> None:
    world.router.change_listen(17860, network_access=False)


def decision(target_id: str | None = "sample-target", **values: Any) -> dict[str, Any]:
    candidate = {
        "target_id": target_id,
        "target_name": f"Sample: {target_id}",
        "kind": "open",
        "verdict": "chosen",
        "reason_code": "router.usual_model",
        "reason": "It is the usual model of this agent.",
        "proof": None,
        "version_id": None,
        "currency": "USD",
        "price_id": "sample-price",
        "cost_picos": 5,
    }
    return {
        "unknown_task": False,
        "rule_ids": [],
        "limit_ids": [],
        "unknown_details": [],
        "reason": "Sample: made up.",
        "candidates": [candidate] if target_id else [],
    } | values


def item(number: int, at: datetime = NOW, **values: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "project_id": "project-1",
        "agent_id": "agent-1",
        "target_id": "sample-target",
        "kind": "open",
        "policy_version_id": "policy-1",
        "policy_number": 1,
        "decision": decision(),
        "result": GatewayResult.ANSWERED,
    }
    fields |= {"id": new_id(), "operation": "chat/completions"} | values
    entry = Entry(at=at, **fields)
    return {"number": number} | entry.as_dict()


def gap(number: int, name: str = "old-start") -> dict[str, Any]:
    times = {"from": NOW.isoformat(), "to": (NOW + timedelta(minutes=1)).isoformat()}
    return {"number": number, "id": name, "gap": times | {"reason": "router.gateway_stopped"}}


def ids(world: World, where: DecisionFilter | None = None) -> list[str]:
    return [e.id for e in world.router.list_decisions(where).items]


# What `serving` hears


@pytest.mark.parametrize(
    ("code", "outcome"),
    [
        ("router.model_refused_request", RequestOutcome.REFUSED),
        ("router.request_too_long", RequestOutcome.REFUSED),
        ("router.model_failed", RequestOutcome.ERROR),
        ("router.answer_too_large", RequestOutcome.ERROR),
    ],
)
def test_a_wrong_request_is_no_error_of_the_version(
    world: World, code: str, outcome: RequestOutcome
) -> None:
    """Else an alert on the errors of a version would ring because of its callers."""
    failed = {"target_id": "old", "version_id": "v1", "endpoint_id": "sample-1", "tries": 1}
    alone: dict[str, Any] = {
        "result": GatewayResult.FAILED,
        "error_code": code,
        "endpoint_id": "sample-2",
    }
    before: dict[str, Any] = {"failed_models": [failed | {"error_code": code, "total_ms": 5.0}]}
    world.router.store("start-1", [item(1, **alone), item(2, **before)])
    found = [(r.endpoint_id, r.outcome) for r in world.serving.requests]
    assert found == [("sample-2", outcome), ("sample-1", outcome)]


# The order and the gaps


def test_the_order_does_not_depend_on_the_clock(world: World) -> None:
    """The second request comes when the clock was just set back by an hour."""
    items = [item(1), item(2, NOW - timedelta(hours=1)), item(3, NOW + timedelta(minutes=1))]
    world.router.store("start-1", items[:2])
    world.router.store("start-1", items[2:])
    assert ids(world) == [i["id"] for i in reversed(items)]
    first = world.router.list_decisions(limit=2)
    second = world.router.list_decisions(cursor=first.next_cursor, limit=2)
    assert [e.id for e in (*first.items, *second.items)] == ids(world)


def test_an_entry_that_comes_twice_counts_once(world: World) -> None:
    items = [item(1), item(2)]
    world.router.store("start-1", items)
    assert world.router.position() == ("start-1", 2)
    world.router.store("start-1", items)
    # A new start of the gateway hands over what an old one had left.
    world.router.store("start-2", [items[0] | {"number": 1}, item(2)])
    assert world.router.usage()[0].requests == 3
    assert world.router.history.state().gaps == ()


def test_missing_numbers_are_a_gap(world: World) -> None:
    """The engine was away for so long that the gateway had to drop entries."""
    world.router.store("start-1", [item(1), item(5)])
    world.router.store("start-1", [item(6), gap(7)])
    counted, unknown = sorted(world.router.history.state().gaps, key=lambda g: g.lost is None)
    assert (counted.lost, counted.reason) == (3, "router.log_full")
    assert (unknown.lost, unknown.reason) == (None, "router.gateway_stopped")
    assert unknown.until - (unknown.since or NOW) == timedelta(minutes=1)
    # The same mark can come again. It is still one gap.
    world.router.store("start-2", [gap(1)])
    assert len(world.router.history.state().gaps) == 2
    assert world.router.usage()[0].requests == 3


def wrong_keys(number: int, agent_id: str | None) -> dict[str, Any]:
    times = {"from": NOW.isoformat(), "to": (NOW + timedelta(minutes=1)).isoformat()}
    values = {"code": "router.many_wrong_keys", "address": "192.0.2.7", "tries": 11}
    return {
        "number": number,
        "id": new_id(),
        "notice": values | times | {"agent_id": agent_id},
    }


def test_many_wrong_keys_are_in_the_activity_log(world: World) -> None:
    agent_id = world.add_agent(None)
    items = [item(1), wrong_keys(2, agent_id), wrong_keys(3, "removed meanwhile")]
    world.router.store("start-1", items)
    world.router.store("start-1", items)
    # Numbers are missing before it.
    world.router.store("start-1", [wrong_keys(9, None)])
    found = [e for e in world.security.audit.entries if e.action == "router.many_wrong_keys"]
    assert [e.details["agent_id"] for e in found] == [agent_id, None, None]
    first = found[0]
    assert (first.category, first.result) == (AuditCategory.SECURITY, AuditResult.REFUSED)
    assert (first.details["address"], first.details["tries"]) == ("192.0.2.7", 11)
    assert first.project_id is not None
    assert len(ids(world)) == 1
    assert [g.lost for g in world.router.history.state().gaps] == [5]


def test_nothing_is_stored_by_half(world: World) -> None:
    broken = item(2) | {"at": "not a time"}
    with pytest.raises(ValueError, match="isoformat"):
        world.router.store("start-1", [item(1), broken])
    assert ids(world) == []
    assert world.router.position() == (None, 0)


# Old entries


def rows_of(world: World, table: type[Any]) -> int:
    with world.database.read_session() as session:
        return session.scalar(select(func.count()).select_from(table)) or 0


def totals(world: World, where: DecisionFilter | None = None) -> list[Any]:
    return world.router.usage(where, by=[UsageGroup.AGENT, UsageGroup.TASK])


def old_and_new(world: World) -> None:
    long_ago = NOW - timedelta(days=DEFAULT_DAYS + 1)
    items = [
        item(1, long_ago, task="a", input_tokens=10, output_tokens=2),
        item(2, long_ago + timedelta(minutes=5), task="a", input_tokens=20, output_tokens=3),
        item(3, long_ago + timedelta(hours=2), result=GatewayResult.FAILED),
        item(4, long_ago, is_test=True),
        item(5, long_ago, agent_id="agent-2", decision=decision(unknown_task=True)),
        item(6, NOW - timedelta(days=3), task="a", input_tokens=5, output_tokens=5),
    ]
    world.router.store("start-1", items)
    world.router.ledger.catch_up()


@pytest.mark.parametrize("group", [2, 10_000])
def test_old_entries_become_sums(world: World, monkeypatch: pytest.MonkeyPatch, group: int) -> None:
    old_and_new(world)
    with world.database.session() as session:
        for number, row in enumerate(session.scalars(select(DecisionRow)), 1):
            row.currency, row.cost_micros, row.cost_picos = "USD", number, 999_999
    where = DecisionFilter(include_tests=True)
    before, traffic = totals(world, where), world.router.usage(DecisionFilter())
    monkeypatch.setattr("nx_engine.modules.router.log_history.GROUP", group)
    history = world.router.history
    object.__setattr__(world.router._parts, "clock", lambda: NOW)
    assert history.summarise() == 5
    # The sums are the same to the last digit, and only the single entries are gone.
    assert totals(world, where) == before
    assert world.router.usage(DecisionFilter()) == traffic
    assert len(ids(world, where)) == 1
    # Entries that are alike share a row, unless they went in different turns.
    assert rows_of(world, LogHourRow) == (4 if group > 2 else 5)
    assert rows_of(world, ExplanationRow) == 1
    assert history.summarise() == 0
    records = [e for e in world.security.audit.entries if e.action == "router.log_summarised"]
    assert sum(int(e.details["entries"] or 0) for e in records) == 5
    state = history.state()
    assert state.oldest_at == NOW - timedelta(days=3)
    assert state.summarised_until is not None
    # A period cuts the sums at the full hour.
    late = DecisionFilter(since=state.summarised_until)
    assert sum(row.requests for row in world.router.usage(late)) == 1
    # A filter for one person finds no sums, because those do not know any person.
    assert world.router.usage(DecisionFilter(user_digest="nobody")) == []


def test_the_use_of_each_key(world: World) -> None:
    agent_id = world.add_agent(None)
    keys = [world.router.add_key(agent_id)[0] for _ in range(3)]
    long_ago = NOW - timedelta(days=DEFAULT_DAYS + 1)

    def with_key(number: int, key: int, at: datetime, **values: Any) -> dict[str, Any]:
        return item(number, at, agent_id=agent_id, key_id=keys[key].id, **values)

    items = [
        with_key(1, 0, long_ago, input_tokens=10, output_tokens=2),
        with_key(2, 0, NOW, input_tokens=20, output_tokens=3, is_test=True),
        with_key(3, 0, NOW - timedelta(hours=1), result=GatewayResult.REFUSED),
        with_key(4, 1, long_ago, input_tokens=5, output_tokens=5),
        with_key(5, 1, long_ago, result=GatewayResult.FAILED),
        item(6, NOW, input_tokens=99, output_tokens=99, key_id="a key of another agent"),
    ]
    world.router.store("start-1", items)
    world.router.ledger.catch_up()
    with world.database.session() as session:
        for number, row in enumerate(session.scalars(select(DecisionRow)), 1):
            row.currency = "USD" if number % 2 else "EUR"
            row.cost_micros, row.cost_picos = number, 600_000
    object.__setattr__(world.router._parts, "clock", lambda: NOW)

    def use(days: int) -> dict[str, KeyUse]:
        return {u.key_id: u for u in world.router.use_of_keys(agent_id, days=days)}

    before = use(365)
    assert before.keys() == {keys[0].id, keys[1].id}
    first = before[keys[0].id]
    assert (first.requests, first.refused, first.failed) == (3, 1, 0)
    assert (first.input_tokens, first.output_tokens) == (30, 5)
    # Two currencies are never added up. 1.6 and 3.6 micro-dollars are 5.2.
    assert first.costs == (Money(2, "EUR", 600_000), Money(5, "USD", 200_000))
    assert (before[keys[1].id].requests, before[keys[1].id].failed) == (2, 1)
    assert use(30).keys() == {keys[0].id}
    assert use(30)[keys[0].id].requests == 2

    # Nothing changes when the old entries become sums.
    assert world.router.history.summarise() == 3
    assert use(365) == before
    last = {k.id: k.last_used_at for k in world.router.agents.keys(agent_id)}
    assert last == {keys[0].id: NOW, keys[1].id: long_ago, keys[2].id: None}


def test_entries_stay_when_the_user_wants_it(world: World) -> None:
    old_and_new(world)
    world.router.history.change_days(None)
    assert world.router.history.summarise() == 0
    world.router.history.change_days(7)
    assert world.router.history.state().days == 7
    for wrong in (0, 6, 5000):
        with pytest.raises(LogDaysError):
            world.router.history.change_days(wrong)
    changes = [e for e in world.security.audit.entries if e.action == "router.log_time_changed"]
    assert [e.details for e in changes] == [
        {"days": None, "before": DEFAULT_DAYS},
        {"days": 7, "before": None},
    ]


# Filters


def test_filters(world: World) -> None:
    person = world.router.digest_of_user("person@example.org")
    talk = world.router.digest_of_conversation("person@example.org")
    assert person != talk
    items = [
        item(1, task="a", result=GatewayResult.REFUSED),
        item(2, agent_id="agent-2", user_digest=person),
        item(3, project_id="project-2", conversation_digest=talk),
        item(4, policy_version_id="policy-2", decision=decision(unknown_task=True)),
        item(5, is_test=True),
        item(6, NOW + timedelta(hours=1), target_id="other", decision=decision("other")),
    ]
    world.router.store("start-1", items)
    cases: list[tuple[Mapping[str, Any], list[int]]] = [
        ({}, [6, 4, 3, 2, 1]),
        ({"include_tests": True}, [6, 5, 4, 3, 2, 1]),
        ({"task": "a"}, [1]),
        ({"results": frozenset({Result.REFUSED, Result.FAILED})}, [1]),
        ({"agent_id": "agent-2"}, [2]),
        ({"user_digest": person}, [2]),
        ({"conversation_digest": talk}, [3]),
        ({"project_id": "project-2"}, [3]),
        ({"policy_version_id": "policy-2"}, [4]),
        ({"unknown_task": True}, [4]),
        ({"target_id": "other"}, [6]),
        ({"until": NOW + timedelta(hours=1)}, [4, 3, 2, 1]),
        ({"since": NOW + timedelta(hours=1)}, [6]),
        ({"agent_id": "agent-2", "task": "a"}, []),
    ]
    for values, numbers in cases:
        found = ids(world, DecisionFilter(**values))
        assert found == [items[n - 1]["id"] for n in numbers], values


def test_an_entry_without_a_decision_is_shown_too(world: World) -> None:
    """The request was too large, so nobody looked for a model."""
    world.router.store("start-1", [item(1, decision=None, target_id=None, kind=None)])
    entry = world.router.list_decisions().items[0]
    assert entry.decision.candidates == ()
    assert "before the router looked for a model" in entry.decision.reason
    with pytest.raises(RouterNotFoundError):
        world.router.get_decision(new_id())


def test_the_details_come_back(world: World) -> None:
    details = {"data_class": "personal", "has_tools": True, "request_tokens": 7}
    values = decision(limit_ids=["limit-1"], unknown_details=["region"])
    world.router.store("start-1", [item(1, details=details, decision=values)])
    entry = world.router.get_decision(ids(world)[0])
    assert entry.details == details
    assert entry.decision.limit_ids == ("limit-1",)
    assert entry.decision.unknown_details == ("region",)
    # A name from a policy that nobody has any more is its ID.
    assert world.router.routing.names_in("policy-1", [], ["limit-1"]) == ([], ["limit-1"])
    assert json.dumps(dict(entry.details))

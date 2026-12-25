"""The checks that the fake and the real module both have to pass.

The sample data of ``nx_engine.fakes.router`` is the common ground: a test for the
real module fills it with the same agents, models and log entries first.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import timedelta

import pytest

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import (
    DecisionEntry,
    DecisionFilter,
    ModelKind,
    Result,
    Rollout,
    RolloutConflictError,
    RolloutState,
    Router,
    RouteRequest,
    RouterError,
    RouterNotFoundError,
    TargetInUseError,
    TargetNotAllowedError,
    TargetSpec,
    UsageGroup,
    Verdict,
)
from nx_engine.fakes import router as sample


def all_entries(
    router: Router, where: DecisionFilter | None = None, limit: int = 200
) -> list[DecisionEntry]:
    items: list[DecisionEntry] = []
    cursor: str | None = None
    while True:
        page = router.list_decisions(where, cursor=cursor, limit=limit)
        items += page.items
        cursor = page.next_cursor
        if cursor is None:
            return items


class RouterContractSuite:
    """Subclass it and give a ``router`` fixture."""

    def test_satisfies_the_interface(self, router: Router) -> None:
        assert isinstance(router, Router)

    # The address

    def test_the_address_is_on_this_computer(self, router: Router) -> None:
        status = router.status()
        assert status.address.startswith("http://127.0.0.1:")
        assert not status.network_access
        assert status.reason

    def test_each_agent_has_its_own_address(self, router: Router) -> None:
        agents = router.list_agents()
        assert len({a.address for a in agents}) == len(agents) > 1
        assert all(a.address.startswith(router.status().address) for a in agents)
        assert all(a.address.endswith("/v1") for a in agents)

    def test_the_address_stays_when_the_model_changes(self, router: Router) -> None:
        before = router.get_agent(sample.CLAIMS_AGENT_ID).address
        _move(router)
        assert router.get_agent(sample.CLAIMS_AGENT_ID).address == before

    def test_agents_of_two_projects_never_mix(self, router: Router) -> None:
        found = router.list_agents(sample.CLAIMS_PROJECT_ID)
        assert [a.id for a in found] == [sample.CLAIMS_AGENT_ID]

    def test_unknown_ids_say_what_to_do(self, router: Router) -> None:
        calls = (
            lambda: router.get_agent("nope"),
            lambda: router.get_target("nope"),
            lambda: router.target_use("nope"),
            lambda: router.get_decision("nope"),
            lambda: router.get_rollout("nope"),
        )
        for call in calls:
            with pytest.raises(RouterNotFoundError) as caught:
                call()
            assert isinstance(caught.value, RouterError)
            assert caught.value.code == "router.not_found"
            assert "nope" in caught.value.detail
            assert caught.value.next_step

    # Models that can answer

    def test_a_tuned_version_is_a_target_under_its_own_id(self, router: Router) -> None:
        found = {t.id: t for t in router.list_targets(line_id=sample.CLAIMS_LINE_ID)}
        assert sample.OLD_VERSION_ID in found
        assert all(t.version_id == t.id for t in found.values())
        assert all(t.kind is ModelKind.TUNED for t in found.values())

    def test_an_outside_model_can_be_added_changed_and_removed(self, router: Router) -> None:
        added = router.register_target(_spec("Sample: Another model"))
        changed = router.register_target(_spec("Sample: New name"), target_id=added.id)
        assert changed.id == added.id
        assert router.get_target(added.id).name == "Sample: New name"
        assert router.target_use(added.id).can_stop
        router.remove_target(added.id)
        assert added.id not in {t.id for t in router.list_targets()}

    def test_a_tuned_version_cannot_be_added_by_hand(self, router: Router) -> None:
        with pytest.raises(TargetNotAllowedError):
            router.register_target(replace(_spec("Sample: A trick"), kind=ModelKind.TUNED))

    def test_a_model_in_use_cannot_be_removed(self, router: Router) -> None:
        use = router.target_use(sample.FRONTIER_TARGET_ID)
        assert use.gets_new_requests
        assert not use.can_stop
        with pytest.raises(TargetInUseError):
            router.remove_target(sample.FRONTIER_TARGET_ID)

    def test_the_old_version_can_stop_after_the_traffic_moved(self, router: Router) -> None:
        assert not router.target_use(sample.OLD_VERSION_ID).can_stop
        _move(router)
        assert router.target_use(sample.OLD_VERSION_ID).can_stop

    # Decisions

    def test_a_task_goes_to_its_tuned_model(self, router: Router) -> None:
        decision = router.decide(_request())
        assert decision.target_id == sample.OLD_VERSION_ID
        chosen = [c for c in decision.candidates if c.verdict is Verdict.CHOSEN]
        assert [c.target_id for c in chosen] == [sample.OLD_VERSION_ID]
        assert chosen[0].evidence is not None
        assert chosen[0].evidence.passed

    def test_an_unknown_task_uses_the_default_route(self, router: Router) -> None:
        decision = router.decide(_request(task="never-heard-of-it"))
        assert decision.task is None
        assert decision.target_id == sample.FRONTIER_TARGET_ID

    def test_a_region_limit_wins(self, router: Router) -> None:
        decision = router.decide(_request(task=None, region="eu"))
        assert decision.target_id is None
        assert {c.verdict for c in decision.candidates} == {Verdict.REFUSED}
        assert {c.reason_code for c in decision.candidates} == {"router.region_not_allowed"}

    def test_every_candidate_has_a_reason(self, router: Router) -> None:
        for candidate in router.decide(_request()).candidates:
            assert candidate.reason_code.startswith("router.")
            assert candidate.reason

    def test_the_same_request_gives_the_same_decision(self, router: Router) -> None:
        assert router.decide(_request()) == router.decide(_request())

    def test_a_dry_run_is_not_logged(self, router: Router) -> None:
        before = len(all_entries(router))
        router.decide(_request())
        assert len(all_entries(router)) == before

    # The log

    def test_pages_hold_every_entry_once_and_the_newest_first(self, router: Router) -> None:
        paged = all_entries(router, limit=7)
        assert [e.id for e in paged] == [e.id for e in all_entries(router)]
        assert len({e.id for e in paged}) == len(paged) > 100
        assert [e.at for e in paged] == sorted((e.at for e in paged), reverse=True)

    def test_an_entry_can_be_opened(self, router: Router) -> None:
        first = router.list_decisions(limit=1).items[0]
        assert router.get_decision(first.id) == first

    def test_test_traffic_is_left_out_unless_asked_for(self, router: Router) -> None:
        assert not any(e.is_test for e in all_entries(router))
        assert any(e.is_test for e in all_entries(router, DecisionFilter(include_tests=True)))

    def test_two_periods_side_by_side_count_each_request_once(self, router: Router) -> None:
        middle = sample.START + timedelta(days=7)
        before = all_entries(router, DecisionFilter(until=middle))
        after = all_entries(router, DecisionFilter(since=middle))
        assert len(before) + len(after) == len(all_entries(router))
        assert any(e.at == middle for e in after)

    def test_filters_work_together(self, router: Router) -> None:
        where = DecisionFilter(line_id=sample.CLAIMS_LINE_ID, results=frozenset({Result.CANCELLED}))
        found = all_entries(router, where)
        assert found
        assert {e.line_id for e in found} == {sample.CLAIMS_LINE_ID}
        assert {e.result for e in found} == {Result.CANCELLED}

    def test_sums_equal_the_entries_they_open(self, router: Router) -> None:
        entries = all_entries(router)
        rows = router.usage(by=[UsageGroup.KIND])
        assert sum(r.requests for r in rows) == len(entries)
        assert sum(r.input_tokens for r in rows) == sum(e.input_tokens or 0 for e in entries)
        assert sum(r.output_tokens for r in rows) == sum(e.output_tokens or 0 for e in entries)
        assert sum(r.requests for r in rows if r.cost is None) == sum(
            e.cost is None for e in entries
        )
        for currency in ("USD", "EUR"):
            zero = Money.zero(currency)
            assert _sum((r.cost for r in rows), zero) == _sum((e.cost for e in entries), zero)

    def test_two_currencies_stay_apart(self, router: Router) -> None:
        currencies = [r.cost.currency if r.cost else None for r in router.usage()]
        assert sorted(currencies, key=str) == ["EUR", None, "USD"]

    def test_no_traffic_is_not_zero(self, router: Router) -> None:
        empty = DecisionFilter(until=sample.START)
        assert list(router.usage(empty)) == []
        latency = router.latency(empty)
        assert latency.requests == 0
        assert latency.total_ms_p95 is None

    def test_p95_is_a_measured_value(self, router: Router) -> None:
        latency = router.latency()
        measured = {e.total_ms for e in all_entries(router)}
        assert latency.total_ms_p95 in measured
        assert latency.total_ms_p50 is not None
        assert latency.total_ms_p95 is not None
        assert latency.total_ms_p50 <= latency.total_ms_p95

    # Moving traffic

    def test_traffic_never_moves_to_a_version_that_did_not_pass(self, router: Router) -> None:
        with pytest.raises(TargetNotAllowedError):
            router.start_rollout(sample.CLAIMS_TASK, sample.FAILED_VERSION_ID, reason="A test.")
        assert not router.target_use(sample.FAILED_VERSION_ID).gets_new_requests

    def test_a_task_moves_in_steps(self, router: Router) -> None:
        rollout = _start(router)
        assert (rollout.percent, rollout.state) == (10, RolloutState.RUNNING)
        assert rollout.missing_requests > 0
        with pytest.raises(RolloutConflictError):
            router.next_step(rollout.id)
        assert router.next_step(rollout.id, reason="Quiet week.").percent == 50
        done = router.next_step(rollout.id, reason="All good.")
        assert (done.percent, done.state) == (100, RolloutState.FINISHED)
        assert router.decide(_request()).target_id == sample.NEW_VERSION_ID
        assert router.list_rollouts() == []

    def test_a_jump_needs_a_reason(self, router: Router) -> None:
        rollout = _start(router)
        with pytest.raises(RolloutConflictError):
            router.next_step(rollout.id, percent=100)
        jumped = router.next_step(rollout.id, percent=100, reason="Urgent fix.")
        assert jumped.state is RolloutState.FINISHED

    def test_a_task_cannot_move_twice_at_once(self, router: Router) -> None:
        _start(router)
        with pytest.raises(RolloutConflictError):
            _start(router)

    def test_a_move_can_be_held_and_taken_back(self, router: Router) -> None:
        rollout = _start(router)
        assert router.hold(rollout.id, reason="Errors.").state is RolloutState.HELD
        back = router.take_back(rollout.id, reason="Errors.")
        assert (back.percent, back.state) == (0, RolloutState.TAKEN_BACK)
        assert router.decide(_request()).target_id == sample.OLD_VERSION_ID
        with pytest.raises(RolloutConflictError):
            router.next_step(rollout.id, reason="Too late.")


def _request(**changes: str | None) -> RouteRequest:
    values: dict[str, str | None] = {
        "agent_id": sample.CLAIMS_AGENT_ID,
        "task": sample.CLAIMS_TASK,
    }
    return RouteRequest(**(values | changes))  # type: ignore[arg-type]


def _spec(name: str) -> TargetSpec:
    return TargetSpec(
        name=name,
        kind=ModelKind.OPEN,
        model_id="sample-open",
        base_url="https://models.example/v1",
        upstream_model="sample-open",
        region="eu",
        price_path="direct:sample-provider",
    )


def _sum(costs: Iterable[Money | None], zero: Money) -> Money:
    return sum((c for c in costs if c is not None and c.currency == zero.currency), start=zero)


def _move(router: Router) -> None:
    """Move all traffic of the sample task from the old version to the new one."""
    router.next_step(_start(router).id, percent=100, reason="Better scores.")


def _start(router: Router) -> Rollout:
    return router.start_rollout(sample.CLAIMS_TASK, sample.NEW_VERSION_ID, reason="Better scores.")

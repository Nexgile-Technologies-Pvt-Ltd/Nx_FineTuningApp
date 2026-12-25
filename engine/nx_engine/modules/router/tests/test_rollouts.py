"""A task that moves in steps: what a person does, and what the app does by itself."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from nx_gateway.decide import Request, decide

from nx_engine.contracts.evaluation import GateStatus, Subject
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.router import (
    ModelKind,
    Rollout,
    RolloutConflictError,
    RolloutState,
    RolloutStep,
    RouteRequest,
    RouterNotFoundError,
    TargetInUseError,
    TargetNotAllowedError,
)
from nx_engine.contracts.security import THE_APP, AuditCategory
from nx_engine.contracts.serving import (
    Endpoint,
    EndpointState,
    ModelRef,
    NotEnoughMemoryError,
    Purpose,
    Switch,
    SwitchState,
)
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID
from nx_engine.fakes.registry import (
    FAILED_GATE_VERSION_ID,
    LIVE_VERSION_ID,
    PASSED_VERSION_ID,
)
from nx_engine.modules.router.policy import RoutingMatch, RoutingTask, with_task_moved
from nx_engine.modules.router.rollout_store import ERRORS_BEFORE_HOLD

from .support import World
from .test_log import item
from .test_policy import CLAIMS, CLAIMS_LINE, FRAUD, activate, live_version, policy, rule

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
STEPS = (
    RolloutStep(percent=10, min_minutes=60, min_requests=3),
    RolloutStep(percent=50, min_requests=2),
    RolloutStep(percent=100),
)


@pytest.fixture
def usual(world: World) -> str:
    return world.add_model(name="Sample: Frontier", kind=ModelKind.FRONTIER, region="us")


@pytest.fixture
def agent(world: World, usual: str) -> str:
    """Claims go to the live version of their line, and a new version passed the tests."""
    world.router.change_listen(17860, network_access=False)
    world.now = NOW
    live_version(world)
    for version_id in (LIVE_VERSION_ID, PASSED_VERSION_ID):
        world.evaluation.set_gate(version_id, GateStatus.PASSED)
    agent = world.add_agent(usual)
    activate(world, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    return agent


def start(world: World, to: str = PASSED_VERSION_ID, **values: Any) -> Rollout:
    fields: dict[str, Any] = {"task": CLAIMS, "reason": "The tests passed.", "steps": STEPS}
    fields |= values
    return world.router.start_rollout(fields.pop("task"), to, **fields)


def share(world: World, agent: str, model: str, task: str = CLAIMS) -> float:
    """By the settings that the gateway has, in percent."""
    book = world.router.snapshot().book
    asked = (
        Request(agent_id=agent, at=NOW, named_task=task, conversation=f"c-{n}")
        for n in range(2_000)
    )
    return 100 * sum(decide(book, r).plan[0] == model for r in asked) / 2_000


def about(percent: int) -> Any:
    """Each run draws other conversations. This is five times the usual difference. The
    tests of the gateway measure it more exactly, with a fixed seed."""
    return pytest.approx(percent, abs=6)


class Log:
    """Entries as the gateway reports them."""

    def __init__(self, world: World) -> None:
        self.world, self.number = world, 0

    def add(self, *answers: str, **values: Any) -> None:
        """ "new" and "old" answered. With "failed", the new one did not, and the old one did."""
        rollout = self.world.router.list_rollouts()[0]
        entries = []
        for answer in answers:
            self.number += 1
            fields: dict[str, Any] = {
                "task": CLAIMS,
                "target_id": PASSED_VERSION_ID if answer == "new" else LIVE_VERSION_ID,
                "rollout_id": rollout.id,
                "rollout_step": rollout.step_index + 1,
                "rollout_new": answer != "old",
                "conversation_digest": "sample",
            }
            entries.append(item(self.number, NOW, **(fields | values)))
        self.world.router.store("start-1", entries)


@pytest.fixture
def log(world: World) -> Log:
    return Log(world)


def actions(world: World) -> list[str]:
    entries = world.security.audit.entries
    return [e.action for e in entries if e.action.startswith("router.move")]


def status(world: World, version_id: str = PASSED_VERSION_ID) -> tuple[VersionStatus, int]:
    version = world.registry.get(version_id)
    return version.status, version.traffic_percent


# The steps


def test_a_new_version_gets_its_share_and_no_more(world: World, agent: str) -> None:
    rollout = start(world)
    assert (rollout.percent, rollout.state) == (10, RolloutState.RUNNING)
    assert (rollout.from_target_id, rollout.to_target_id) == (LIVE_VERSION_ID, PASSED_VERSION_ID)
    assert share(world, agent, PASSED_VERSION_ID) == about(10)
    assert share(world, agent, PASSED_VERSION_ID, task=FRAUD) == 0
    assert status(world) == (VersionStatus.CANARY, 10)
    endpoint = world.router.targets.endpoint_of(PASSED_VERSION_ID)
    assert endpoint is not None
    assert endpoint.purpose is Purpose.PRODUCTION
    assert "router.rollout.changed" in world.published


def test_little_traffic_says_how_many_requests_are_missing(
    world: World, agent: str, log: Log
) -> None:
    rollout = start(world)
    assert rollout.missing_requests == 3
    log.add("new", "old", "old")
    now = world.router.get_rollout(rollout.id)
    assert (now.requests, now.errors, now.missing_requests) == (1, 0, 2)
    with pytest.raises(RolloutConflictError) as caught:
        world.router.next_step(rollout.id)
    assert caught.value.detail == "This step still needs 2 more requests and 61 more minutes."
    log.add("new", "new")
    world.now = NOW + timedelta(minutes=59, seconds=1)
    with pytest.raises(RolloutConflictError, match=r"needs 1 more minutes\."):
        world.router.next_step(rollout.id)


def test_the_next_step_needs_a_person(world: World, agent: str, log: Log) -> None:
    rollout = start(world)
    log.add("new", "new", "new")
    world.now = NOW + timedelta(days=30)
    for _ in range(3):
        world.router.rollouts.look_after()
    assert world.router.get_rollout(rollout.id).percent == 10
    after = world.router.next_step(rollout.id)
    assert (after.percent, after.requests, after.missing_requests) == (50, 0, 2)
    assert share(world, agent, PASSED_VERSION_ID) == about(50)
    assert status(world) == (VersionStatus.CANARY, 50)
    last = [e for e in world.security.audit.entries if e.action == "router.move_step"][-1]
    assert last.category is AuditCategory.DEPLOYMENT
    assert (last.details["percent_before"], last.details["percent"]) == (10, 50)


def test_a_jump_from_10_to_100_needs_a_reason(world: World, agent: str) -> None:
    rollout = start(world)
    with pytest.raises(RolloutConflictError, match="A jump over the plan needs a reason"):
        world.router.next_step(rollout.id, percent=100)
    for wrong in (10, 60):
        with pytest.raises(RolloutConflictError, match="not a later step"):
            world.router.next_step(rollout.id, percent=wrong, reason="An urgent fix.")
    done = world.router.next_step(rollout.id, percent=100, reason="An urgent fix.")
    assert done.state is RolloutState.FINISHED
    move = world.router.rollout_store.get(rollout.id)
    assert [(s.percent, s.reason) for s in move.steps] == [
        (10, "The tests passed."),
        (100, "An urgent fix."),
    ]


def test_a_task_moves_once_at_a_time_and_two_tasks_can_move_together(
    world: World, agent: str
) -> None:
    other = world.add_model(name="Sample: Open model")
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    tasks = [RoutingTask(name=n, line_id=CLAIMS_LINE_ID) for n in (CLAIMS, "Letters")]
    activate(world, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,)), tasks=tasks))
    rollout = start(world)
    with pytest.raises(RolloutConflictError, match="already moves"):
        start(world)
    second = start(world, other, task="Letters", steps=(RolloutStep(percent=50), STEPS[-1]))
    assert share(world, agent, PASSED_VERSION_ID) == about(10)
    assert share(world, agent, other, "Letters") == about(50)
    # One goes back, and the other one stays where it is.
    world.router.take_back(rollout.id, reason="Not needed.")
    assert share(world, agent, PASSED_VERSION_ID) == 0
    assert share(world, agent, other, "Letters") == about(50)
    assert [r.id for r in world.router.list_rollouts()] == [second.id]
    # A version that went back needs a new release first. That is a rule of the registry.
    with pytest.raises(TargetNotAllowedError, match="is not released"):
        start(world)
    world.registry.allow(PASSED_VERSION_ID)
    assert start(world).state is RolloutState.RUNNING


def test_when_the_registry_refuses_nothing_is_left_running(world: World, agent: str) -> None:
    """A line can have one canary at most."""
    other = replace(world.registry.get(PASSED_VERSION_ID), id="sample-other", number=8)
    world.registry.versions[other.id] = other
    world.registry.allow(other.id)
    world.registry.set_status(other.id, VersionStatus.CANARY, reason="Sample", traffic_percent=5)
    with pytest.raises(TargetNotAllowedError):
        start(world)
    assert world.router.list_rollouts(active_only=False) == []
    assert world.router.targets.endpoint_of(PASSED_VERSION_ID) is None


@pytest.mark.parametrize(
    "percents", [(), (10, 50), (50, 10, 100), (10, 10, 100), (0, 100), (10, 100, 110)]
)
def test_a_plan_grows_and_ends_at_100(world: World, agent: str, percents: tuple[int, ...]) -> None:
    with pytest.raises(RolloutConflictError, match="the last one is 100%"):
        start(world, steps=[RolloutStep(percent=p) for p in percents])
    assert world.router.list_rollouts(active_only=False) == []


def test_only_a_released_model_with_passed_tests_can_get_a_task(world: World, agent: str) -> None:
    untested = world.add_model(name="Sample: Untested")
    for model, text in (
        (FAILED_GATE_VERSION_ID, "is not released"),
        (untested, f"has not passed the tests for “{CLAIMS}”"),
    ):
        with pytest.raises(TargetNotAllowedError, match=text):
            start(world, model)
    with pytest.raises(RouterNotFoundError):
        start(world, "nobody")
    with pytest.raises(RolloutConflictError, match="has no task"):
        start(world, task="Never heard of it")
    with pytest.raises(RolloutConflictError, match="already gets the task"):
        start(world, LIVE_VERSION_ID)
    assert world.router.list_rollouts(active_only=False) == []
    assert status(world) == (VersionStatus.CANDIDATE, 0)


def test_when_several_models_get_the_task_a_person_says_which_one_gives_it_away(
    world: World, usual: str, agent: str
) -> None:
    other = world.add_model(name="Sample: Open model")
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    rules = [
        rule("Mine", CLAIMS_LINE, tasks=(CLAIMS,), data_classes=("public",)),
        rule("Rest", usual, tasks=(CLAIMS,)),
    ]
    activate(world, policy(*rules, data_classes=("public",)))
    with pytest.raises(RolloutConflictError, match="Several models get the task"):
        start(world, other)
    # A new version follows the live one of its own line without a question.
    assert start(world).from_target_id == LIVE_VERSION_ID
    world.router.take_back(world.router.list_rollouts()[0].id, reason="Sample")
    assert start(world, other, from_target_id=usual).from_target_id == usual


# When the new model fails


def test_a_step_is_on_hold_after_failures_in_a_row(world: World, agent: str, log: Log) -> None:
    rollout = start(world)
    log.add(*["failed"] * (ERRORS_BEFORE_HOLD - 1), "new", "failed", "old", "failed")
    assert world.router.get_rollout(rollout.id).state is RolloutState.RUNNING
    log.add(*["failed"] * (ERRORS_BEFORE_HOLD - 2))
    held = world.router.get_rollout(rollout.id)
    assert (held.state, held.percent) == (RolloutState.HELD, 10)
    assert f"gave no answer to {ERRORS_BEFORE_HOLD} requests in a row" in held.state_reason
    assert held.errors == 2 * ERRORS_BEFORE_HOLD - 1
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.actor.name) == ("router.move_held", THE_APP.name)

    # The share stays, and the gateway passes each failed request on.
    assert share(world, agent, PASSED_VERSION_ID) == about(10)
    log.add("new", "new", "new")
    world.now = NOW + timedelta(hours=2)
    world.router.rollouts.look_after()
    with pytest.raises(RolloutConflictError, match="on hold"):
        world.router.next_step(rollout.id)
    assert world.router.next_step(rollout.id, reason="It was the network.").percent == 50


def test_a_key_that_is_not_there_yet_is_no_mistake_of_the_new_model(
    world: World, agent: str, log: Log
) -> None:
    """The gateway has just started again, and the engine has not sent the keys yet."""
    rollout = start(world)
    missing = {
        "target_id": PASSED_VERSION_ID,
        "error_code": "router.model_key_missing",
        "endpoint_id": None,
    }
    log.add(*["failed"] * ERRORS_BEFORE_HOLD, failed_models=[missing])
    log.add("new", result="failed", error_code="router.model_key_missing")
    found = world.router.get_rollout(rollout.id)
    assert (found.state, found.errors) == (RolloutState.RUNNING, 0)
    log.add("failed", failed_models=[missing | {"error_code": "router.model_error"}])
    assert world.router.get_rollout(rollout.id).errors == 1


def test_requests_that_a_stopped_gateway_left_open_are_no_mistake_of_the_new_model(
    world: World, agent: str, log: Log
) -> None:
    """Perhaps the model had answered all of them. Nobody can know it."""
    rollout = start(world)
    stopped = {"result": "interrupted", "error_code": "router.gateway_stopped"}
    log.add(*["new"] * ERRORS_BEFORE_HOLD, **stopped, endpoint_id="sample-endpoint")
    found = world.router.get_rollout(rollout.id)
    assert (found.state, found.errors) == (RolloutState.RUNNING, 0)
    assert world.serving.requests == []


def test_what_the_caller_did_wrong_is_no_mistake_of_the_new_model(
    world: World, agent: str, log: Log
) -> None:
    rollout = start(world)
    log.add(*["new"] * 9, result="refused")
    log.add(*["new"] * 9, result="cancelled")
    log.add("new", "new", result="failed")
    now = world.router.get_rollout(rollout.id)
    assert (now.state, now.requests, now.errors) == (RolloutState.RUNNING, 20, 2)


def test_test_traffic_and_requests_without_a_conversation(
    world: World, agent: str, log: Log
) -> None:
    rollout = start(world)
    log.add("new", "old", is_test=True)
    log.add("new", "old", conversation_digest=None)
    log.add("old", "old")
    known = {"conversation": {"by": "text", "state": "kept"}}
    log.add("old", conversation_digest="d", details=known)
    step = world.router.rollout_store.get(rollout.id).now
    assert (step.requests, step.old_requests, step.without_conversation) == (1, 4, 3)
    assert step.measured_percent == 20


def test_a_late_entry_counts_for_the_step_that_chose_its_model(
    world: World, agent: str, log: Log
) -> None:
    rollout = start(world)
    late = item(1, NOW, rollout_id=rollout.id, rollout_step=1, rollout_new=True)
    world.router.next_step(rollout.id, reason="Quiet week.")
    world.router.store("start-1", [late])
    world.router.store("start-1", [late])
    first, second = world.router.rollout_store.get(rollout.id).steps
    assert (first.requests, second.requests) == (1, 0)


def test_a_version_that_loses_its_release_puts_the_step_on_hold(world: World, agent: str) -> None:
    rollout = start(world)
    world.registry.disallow(PASSED_VERSION_ID, "Sample: the release was withdrawn.")
    assert share(world, agent, PASSED_VERSION_ID) == 0
    world.router.rollouts.look_after()
    held = world.router.get_rollout(rollout.id)
    assert held.state is RolloutState.HELD
    assert "the release was withdrawn" in held.state_reason


def test_a_model_server_that_fails_puts_the_step_on_hold(world: World, agent: str) -> None:
    rollout = start(world)
    change_server(world, state=EndpointState.FAILED, reason="Sample: out of memory.")
    # Nobody waits for a dead server, and none of these requests counts as a mistake.
    assert share(world, agent, LIVE_VERSION_ID) == 100
    assert world.router.snapshot().bundle.settings.moves == ()
    world.router.rollouts.look_after()
    held = world.router.get_rollout(rollout.id)
    assert (held.state, held.percent) == (RolloutState.HELD, 10)
    assert "out of memory" in held.state_reason


def change_server(world: World, version_id: str = PASSED_VERSION_ID, **values: Any) -> Endpoint:
    endpoint = next(
        e for e in world.serving.servers.values() if e.model == ModelRef.version(version_id)
    )
    world.serving.servers[endpoint.id] = replace(endpoint, **values)
    return endpoint


# The new model starts, and the app restarts


@pytest.fixture
def slow_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    really_start = world.serving.start

    def starting(model: ModelRef, purpose: Purpose) -> Endpoint:
        really_start(model, purpose)
        change_server(world, model.id, state=EndpointState.STARTING)
        return world.serving.endpoints()[0]

    monkeypatch.setattr(world.serving, "start", starting)


@pytest.mark.usefixtures("agent", "slow_start")
def test_the_share_begins_when_the_new_version_is_ready(world: World) -> None:
    rollout = start(world)
    assert "is starting" in rollout.state_reason
    assert world.router.snapshot().bundle.settings.moves == ()
    with pytest.raises(RolloutConflictError, match="still starting"):
        world.router.next_step(rollout.id, reason="No time to wait.")
    world.router.rollouts.look_after()
    assert world.router.get_rollout(rollout.id).state is RolloutState.RUNNING

    world.now = NOW + timedelta(minutes=5)
    change_server(world, state=EndpointState.READY)
    world.router.rollouts.look_after()
    move = world.router.rollout_store.get(rollout.id)
    assert move.state_reason == "The tests passed."
    # The minimum time begins only now.
    assert move.earliest_next == NOW + timedelta(minutes=65)
    assert len(world.router.snapshot().bundle.settings.moves) == 1


def test_after_a_restart_the_step_and_the_assignments_are_the_same(
    world: World, agent: str, log: Log
) -> None:
    rollout = start(world)
    world.router.next_step(rollout.id, reason="Quiet week.")
    log.add("new", "old")
    before, settings = world.router.get_rollout(rollout.id), world.router.snapshot().bundle.settings
    # The model servers end with the app. `serving` starts the live one again.
    server = change_server(world, state=EndpointState.STOPPED)

    world.router = world.service()
    assert world.router.get_rollout(rollout.id) == before
    world.router.rollouts.look_after()
    again = world.router.targets.endpoint_of(PASSED_VERSION_ID)
    assert again is not None
    assert again.id != server.id
    after = world.router.snapshot().bundle.settings
    assert after.moves == settings.moves
    assert after.moves[0].percent == 50
    assert world.router.get_rollout(rollout.id) == before


@pytest.mark.usefixtures("agent")
def test_no_room_for_the_new_version(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = 0

    def no_room(model: ModelRef, purpose: Purpose) -> Endpoint:
        nonlocal asked
        asked += 1
        raise NotEnoughMemoryError("Sample: there is no room for a second model.")

    really_start = world.serving.start
    monkeypatch.setattr(world.serving, "start", no_room)
    with pytest.raises(TargetNotAllowedError, match="no room for a second model"):
        start(world)
    assert world.router.list_rollouts(active_only=False) == []
    assert status(world) == (VersionStatus.CANDIDATE, 0)

    # The same during a move: on hold, and it does not try again all the time.
    world.router.targets.forget_checks()
    monkeypatch.setattr(world.serving, "start", really_start)
    rollout = start(world)
    change_server(world, state=EndpointState.STOPPED)
    world.router.targets.forget_checks()
    monkeypatch.setattr(world.serving, "start", no_room)
    asked = 0
    for _ in range(5):
        world.router.rollouts.look_after()
    assert asked == 1
    assert world.router.get_rollout(rollout.id).state is RolloutState.HELD


# The last step


def finish(world: World, rollout: Rollout) -> Rollout:
    return world.router.next_step(rollout.id, percent=100, reason="All good.")


def test_after_the_last_step_the_new_version_is_the_live_one(world: World, agent: str) -> None:
    before = world.router.routing.policies.active()
    done = finish(world, start(world))
    assert (done.state, done.percent, done.missing_requests) == (RolloutState.FINISHED, 100, 0)
    route = world.serving.route(CLAIMS_LINE_ID)
    assert route is not None
    assert route.version_id == PASSED_VERSION_ID
    assert status(world) == (VersionStatus.LIVE, 100)
    assert status(world, LIVE_VERSION_ID)[0] is VersionStatus.ROLLBACK_TARGET
    # The policy names the line, so it needs no change.
    assert world.router.routing.policies.active() == before
    assert world.router.snapshot().bundle.settings.moves == ()
    assert share(world, agent, PASSED_VERSION_ID) == 100
    assert actions(world) == ["router.move_started", "router.move_step", "router.move_finished"]
    for change in (
        lambda: world.router.next_step(done.id, reason="Again."),
        lambda: world.router.hold(done.id, reason="Too late."),
        lambda: world.router.take_back(done.id, reason="Too late."),
    ):
        with pytest.raises(RolloutConflictError, match="already ended"):
            change()


def test_the_first_version_of_a_line_takes_over_from_a_frontier_model(
    world: World, usual: str
) -> None:
    world.evaluation.set_gate(PASSED_VERSION_ID, GateStatus.PASSED)
    agent = world.add_agent(usual)
    activate(world, policy(rule("Claims", CLAIMS_LINE, usual, tasks=(CLAIMS,), choose="in_order")))
    rollout = start(world)
    assert rollout.from_target_id == usual
    assert share(world, agent, PASSED_VERSION_ID) == about(10)
    assert finish(world, rollout).state is RolloutState.FINISHED
    assert share(world, agent, PASSED_VERSION_ID) == 100
    assert world.router.routing.policies.active().number == 2


def test_a_move_between_two_models_changes_the_policy_at_the_end(
    world: World, usual: str, agent: str
) -> None:
    other = world.add_model(name="Sample: Open model")
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    both = rule("Both", usual, tasks=(CLAIMS, FRAUD), choose="in_order")
    # The frontier model has no proof, so it only answers as the usual model of the agent.
    before = activate(world, policy(both))
    done = finish(world, start(world, other))
    assert done.state is RolloutState.FINISHED
    after = world.router.routing.policies.active()
    assert after.number == before.number + 1
    assert after.author == THE_APP.name
    assert "has moved from “Sample: Frontier” to “Sample: Open model”" in after.reason
    assert share(world, agent, other) == 100
    assert share(world, agent, usual, FRAUD) == 100
    # One click brings the old way back.
    world.router.return_to(before.id)
    assert share(world, agent, usual) == 100


def test_the_line_switches_only_when_every_task_that_uses_it_has_moved(
    world: World, agent: str
) -> None:
    tasks = [RoutingTask(name=n, line_id=CLAIMS_LINE_ID) for n in (CLAIMS, "Letters")]
    activate(world, policy(rule("Line", CLAIMS_LINE), tasks=tasks))
    first = finish(world, start(world))
    assert (first.percent, first.state) == (100, RolloutState.RUNNING)
    assert "Its model line is also for “Letters”" in first.state_reason
    world.router.rollouts.look_after()
    assert share(world, agent, PASSED_VERSION_ID) == 100
    assert share(world, agent, LIVE_VERSION_ID, "Letters") == 100

    second = start(world, task="Letters")
    # The registry has one share for a version, and the largest one counts.
    assert status(world) == (VersionStatus.CANARY, 99)
    assert share(world, agent, PASSED_VERSION_ID, "Letters") == about(10)
    assert finish(world, second).state is RolloutState.FINISHED
    world.router.rollouts.look_after()
    assert world.router.get_rollout(first.id).state is RolloutState.FINISHED
    assert share(world, agent, PASSED_VERSION_ID, "Letters") == 100


@pytest.mark.usefixtures("agent")
def test_a_person_can_end_a_move_that_waits(world: World) -> None:
    tasks = [RoutingTask(name=n, line_id=CLAIMS_LINE_ID) for n in (CLAIMS, "Letters")]
    activate(world, policy(rule("Line", CLAIMS_LINE), tasks=tasks))
    rollout = finish(world, start(world))
    with pytest.raises(RolloutConflictError, match="last step already"):
        world.router.next_step(rollout.id)
    done = world.router.next_step(rollout.id, reason="Both can go now.")
    assert done.state is RolloutState.FINISHED


@pytest.mark.usefixtures("agent")
def test_a_switch_that_takes_time_or_fails(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    states: Iterator[SwitchState] = iter([SwitchState.STARTING, SwitchState.CHECKING])
    calls: list[str] = []

    def slow_switch(line_id: str, version_id: str, **values: Any) -> Switch:
        calls.append(version_id)
        return Switch(
            id=f"switch-{len(calls)}",
            line_id=line_id,
            from_version_id=LIVE_VERSION_ID,
            to_version_id=version_id,
            is_rollback=False,
            state=next(states),
            started_at=NOW,
            reason="Sample: the health check failed.",
        )

    really_switch = world.serving.switch
    monkeypatch.setattr(world.serving, "switch", slow_switch)
    monkeypatch.setattr(
        world.serving, "get_switch", lambda switch_id: slow_switch(CLAIMS_LINE_ID, switch_id)
    )
    rollout = finish(world, start(world))
    assert (rollout.state, rollout.percent) == (RolloutState.RUNNING, 100)
    assert "is switching" in rollout.state_reason
    world.router.rollouts.look_after()
    assert calls == [PASSED_VERSION_ID, "switch-1"]

    states = iter([SwitchState.FAILED])
    world.router.rollouts.look_after()
    held = world.router.get_rollout(rollout.id)
    assert (held.state, held.percent) == (RolloutState.HELD, 100)
    assert "the health check failed" in held.state_reason

    # A new try, or the way back. Both work.
    monkeypatch.setattr(world.serving, "switch", really_switch)
    done = world.router.next_step(rollout.id, reason="Try the switch again.")
    assert done.state is RolloutState.FINISHED


@pytest.mark.usefixtures("agent")
def test_a_switch_on_the_serving_screen_ends_the_move(world: World) -> None:
    rollout = start(world)
    live_version(world, PASSED_VERSION_ID)
    assert world.router.snapshot().bundle.settings.moves == ()
    world.router.rollouts.look_after()
    assert world.router.get_rollout(rollout.id).state is RolloutState.FINISHED
    assert status(world) == (VersionStatus.LIVE, 100)


# Back


def test_take_back_returns_every_request_at_once(
    world: World, agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rollout = start(world)
    held = world.router.hold(rollout.id, reason="The answers look strange.")
    assert (held.state, held.percent) == (RolloutState.HELD, 10)
    back = world.router.take_back(rollout.id, reason="The answers are wrong.")
    assert (back.state, back.percent) == (RolloutState.TAKEN_BACK, 0)
    assert share(world, agent, LIVE_VERSION_ID) == 100
    assert status(world) == (VersionStatus.CANDIDATE, 0)
    assert actions(world) == ["router.move_started", "router.move_held", "router.move_taken_back"]

    # Its server ends only after its last answer.
    open_requests: list[int | None] = [0, None, 1]
    monkeypatch.setattr(world.router.servers, "_in_flight", lambda _: open_requests.pop())
    for _ in range(2):  # One request is open, and then the gateway does not answer.
        world.router.rollouts.look_after()
        assert world.router.targets.endpoint_of(PASSED_VERSION_ID) is not None
    world.router.rollouts.look_after()
    assert world.router.targets.endpoint_of(PASSED_VERSION_ID) is None


@pytest.mark.usefixtures("agent")
def test_a_server_that_was_there_before_the_move_stays(world: World) -> None:
    world.serving.start(ModelRef.version(PASSED_VERSION_ID), Purpose.PRODUCTION)
    rollout = start(world)
    world.router.take_back(rollout.id, reason="Not needed.")
    world.router.rollouts.look_after()
    assert world.router.targets.endpoint_of(PASSED_VERSION_ID) is not None


@pytest.mark.usefixtures("agent")
def test_each_action_needs_a_reason(world: World) -> None:
    rollout = start(world)
    for text in ("", "  ", "x" * 501):
        for action in (world.router.hold, world.router.take_back, world.router.next_step):
            with pytest.raises(RolloutConflictError, match="needs a reason"):
                action(rollout.id, reason=text)
        with pytest.raises(RolloutConflictError, match="needs a reason"):
            start(world, reason=text)


def test_a_model_that_gets_a_task_cannot_be_removed(world: World, agent: str) -> None:
    other = world.add_model(name="Sample: Open model")
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("sample-open-student"))
    rollout = start(world, other)
    with pytest.raises(TargetInUseError):
        world.router.remove_target(other)
    world.router.take_back(rollout.id, reason="Not needed.")
    world.router.remove_target(other)


def test_the_test_field_shows_the_side_of_a_conversation(world: World, agent: str) -> None:
    start(world)

    def ask(name: str | None) -> str | None:
        request = RouteRequest(agent_id=agent, task=CLAIMS, conversation_id=name)
        return world.router.decide(request).target_id

    assert ask(None) == LIVE_VERSION_ID
    assert {ask(f"c-{n}") for n in range(100)} == {LIVE_VERSION_ID, PASSED_VERSION_ID}


# The policy after a move


def test_only_the_rules_of_the_task_change() -> None:
    before = policy(
        rule("Personal", "special", tasks=(CLAIMS,), data_classes=("personal",)),
        rule("Mine", "old", "third", tasks=(CLAIMS,)),
        rule("Everything", "third", "old").model_copy(update={"last": "old"}),
        rule("Fraud", "old", tasks=(FRAUD,)),
    )
    after = with_task_moved(before, CLAIMS, "old", "new", agents=["agent-1"])
    kept = [r.name for r in after.rules if r in before.rules]
    assert kept == ["Personal", "Everything", "Fraud"]
    names = [r.name for r in after.rules]
    assert len(set(names)) == len(names) == 6
    mine, everything, usual = (r for r in after.rules if r not in before.rules)
    assert [r.when.tasks for r in (mine, everything, usual)] == [(CLAIMS,)] * 3
    assert mine.models == ("new", "old", "third")
    assert (everything.models, everything.last) == (("new", "old", "third"), "old")
    assert names.index(everything.name) == names.index("Everything") - 1
    assert usual.when == RoutingMatch(tasks=(CLAIMS,), agents=("agent-1",))
    assert FRAUD_LINE_ID in {t.line_id for t in after.tasks}

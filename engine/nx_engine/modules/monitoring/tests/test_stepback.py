"""The app steps back from a live version that clearly fails (MON-6), and from no other one."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from nx_engine.contracts.monitoring import (
    AlertKind,
    BackStepState,
    CheckState,
    FailureCause,
    FailureRule,
    HealthState,
    StepBack,
    StepBackNotFoundError,
    StepBackRules,
    StepBackRulesNotValidError,
    StepBackState,
    StepBackTo,
    WatchState,
)
from nx_engine.contracts.projects import Outcome, Stage
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.router import GatewayState
from nx_engine.contracts.security import LOCAL_USER, THE_APP
from nx_engine.core.errors import ConflictError, InvalidError
from nx_engine.core.ids import new_id
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID
from nx_engine.fakes.registry import (
    LIVE_VERSION_ID,
    PASSED_VERSION_ID,
    ROLLBACK_VERSION_ID,
)
from nx_engine.fakes.router import FRONTIER_TARGET_ID, OPEN_TARGET_ID

from .road import NO_ROOM, Road, take_back_in_registry
from .support import GOOD, Part, World, lose_first_alert

BROKEN = (1.0, "router.model_failed")


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path / "test.db")


@pytest.fixture
def road(world: World) -> Road:
    """Ten quiet minutes lie behind it."""
    road = Road(world)
    road.drive(10)
    assert road.watch().open is None
    return road


def opened(road: Road) -> StepBack:
    found = road.watch().open
    assert found is not None
    return found


def ways(found: StepBack) -> list[tuple[str, StepBackTo, BackStepState]]:
    return [(step.version_name, step.to, step.state) for step in found.steps]


def live(world: World) -> str | None:
    version = world.registry.live(CLAIMS_LINE_ID)
    return None if version is None else version.id


def audited(world: World, action: str) -> list[dict[str, object]]:
    return [dict(it.details) for it in world.security.audit.entries if it.action == action]


# A planted failure


@pytest.mark.parametrize(
    ("share", "a_minute"), [(1.0, 10), (1.0, 60), (1.0, 3), (0.7, 10), (0.5, 60)]
)
def test_a_failing_version_is_left_within_the_set_time(
    world: World, road: Road, share: float, a_minute: float
) -> None:
    road.a_minute = a_minute
    road.bad[LIVE_VERSION_ID] = (share, "router.model_failed")
    took = road.drive(30, until=lambda: live(world) == ROLLBACK_VERSION_ID)
    assert took <= StepBackRules().minutes
    found = opened(road)
    assert found.state is StepBackState.STEPPED_BACK
    assert found.summary == "v3 failed. Now v2 answers."
    assert ways(found) == [("v3", StepBackTo.LAST_GOOD_VERSION, BackStepState.DONE)]
    [step] = found.steps
    assert step.rule is FailureRule.ERRORS
    assert "got no answer from it" in step.reason
    assert "its model server gave an error" in step.reason


def test_the_set_time_can_be_shorter(world: World, road: Road) -> None:
    world.service.step_backs.set_rules(
        CLAIMS_LINE_ID, StepBackRules(minutes=3, fewest_requests=10), actor=LOCAL_USER
    )
    road.bad[LIVE_VERSION_ID] = BROKEN
    assert road.drive(30, until=lambda: live(world) == ROLLBACK_VERSION_ID) <= 3


def test_users_noticed_nothing_because_another_model_answered(world: World, road: Road) -> None:
    """The log then says "answered", and the failure is only in the list of the models."""
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    assert not [it for it in world.router.entries if it.result == "failed"]
    assert opened(road).state is StepBackState.STEPPED_BACK


def test_each_step_is_in_the_run_log_and_the_activity_log(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    [step] = opened(road).steps
    logged = [entry.event for entry in world.projects.entries if entry.event.run_id == step.id]
    assert {event.outcome for event in logged} == {Outcome.STARTED, Outcome.SUCCEEDED}
    assert all(event.stage is Stage.MONITOR and event.reason == step.reason for event in logged)
    for action in ("monitoring.step_back_started", "monitoring.step_back_ended"):
        [details] = audited(world, action)
        assert details["version_id"] == LIVE_VERSION_ID
        assert details["to_version_id"] == ROLLBACK_VERSION_ID
        assert details["reason"]
    assert all(
        entry.actor == THE_APP
        for entry in world.security.audit.entries
        if entry.action.startswith("monitoring.step_back")
    )
    assert world.serving.asked == [
        (ROLLBACK_VERSION_ID, f"The app stepped back by itself. {step.reason}")
    ]


def test_there_is_one_alert_with_the_reason(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    road.drive(20)
    [alert] = world.alerts(AlertKind.STEPPED_BACK)
    assert alert.title == "Sample: Claims triage: v3 failed. Now v2 answers."
    assert "requests in the last" in alert.detail
    assert "until a person has looked" in alert.detail
    assert world.watch().state is WatchState.NEEDS_ATTENTION


# False alarms


def test_a_few_errors_move_nothing(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = (0.1, "router.model_failed")
    road.drive(180)
    assert road.watch().open is None
    assert live(world) == LIVE_VERSION_ID
    [health] = road.watch().versions
    assert health.state is HealthState.WORKS and health.failed > 0


def test_a_short_break_moves_nothing(world: World, road: Road) -> None:
    for _ in range(5):
        road.bad[LIVE_VERSION_ID] = BROKEN
        road.drive(1)
        road.bad.clear()
        road.drive(20)
    assert road.watch().open is None


def test_requests_that_do_not_fit_say_nothing_about_the_version(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = (0.9, "router.model_refused_request")
    road.drive(30)
    assert road.watch().open is None


def test_too_few_requests_are_named_and_never_called_healthy(world: World, road: Road) -> None:
    road.a_minute = 0.5
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(12)
    road.a_minute = 0
    road.drive(3)
    [health] = road.watch().versions
    assert health.state is HealthState.TOO_FEW
    assert "20 are needed to say anything" in health.reason
    road.drive(12)
    [health] = road.watch().versions
    assert (health.state, health.requests) == (HealthState.TOO_FEW, 0)


def test_what_is_over_moves_nothing(world: World, road: Road) -> None:
    """The app was busy or slept while the version failed, and it works again."""
    road.a_minute = 30
    road.bad[LIVE_VERSION_ID] = BROKEN
    looks = world.service.step_backs
    tick, looks.tick = looks.tick, lambda: None  # type: ignore[method-assign]
    road.drive(5)
    road.bad.clear()
    road.breakers.clear()
    road.drive(4)
    looks.tick = tick  # type: ignore[method-assign]
    looks.tick()
    assert road.watch().open is None
    [health] = road.watch().versions
    assert health.state is HealthState.NOT_CLEAR


def test_what_failed_before_the_app_was_closed_does_not_count(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(3)
    assert road.watch().open is None, "the test needs a failure that was not found yet"
    road.bad.clear()
    road.breakers.clear()
    world.new_service()
    road.drive(20)
    assert road.watch().open is None


# The lock


def test_values_that_jump_around_the_limit_move_the_traffic_once(world: World, road: Road) -> None:
    road.a_minute = 30
    for _ in range(12):
        road.bad = {LIVE_VERSION_ID: BROKEN}
        road.drive(12)
        road.bad = {}
        road.drive(12)
    assert [it[0] for it in world.serving.asked] == [ROLLBACK_VERSION_ID]
    assert live(world) == ROLLBACK_VERSION_ID
    assert len(opened(road).steps) == 1


def test_there_is_no_way_forward_without_a_person(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    road.bad.clear()
    road.drive(180)
    assert live(world) == ROLLBACK_VERSION_ID
    assert opened(road).state is StepBackState.STEPPED_BACK
    failed = world.registry.get(LIVE_VERSION_ID)
    assert failed.status is VersionStatus.CANDIDATE
    assert not world.registry.can_serve(LIVE_VERSION_ID).allowed, "it needs a new release"


def test_a_person_closes_it_with_a_reason(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    steps = world.service.step_backs
    found = opened(road)
    with pytest.raises(InvalidError):
        steps.close(found.id, reason="  ", let_answer=False, actor=LOCAL_USER)
    closed = steps.close(found.id, reason="Bad file.", let_answer=False, actor=LOCAL_USER)
    assert (closed.state, closed.close_reason) == (StepBackState.CLOSED, "Bad file.")
    assert closed.closed_by == LOCAL_USER.name
    assert world.alerts(AlertKind.STEPPED_BACK) == []
    watch = road.watch()
    assert watch.open is None and watch.earlier == (closed,)
    assert steps.close(found.id, reason="Again.", let_answer=False, actor=LOCAL_USER) == closed
    with pytest.raises(StepBackNotFoundError):
        steps.close(new_id(), reason="Which?", let_answer=False, actor=LOCAL_USER)
    [entry] = [
        it for it in world.security.audit.entries if it.action == "monitoring.step_back_closed"
    ]
    assert entry.actor == LOCAL_USER


def test_closing_the_alert_closes_it_too(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    [alert] = world.alerts(AlertKind.STEPPED_BACK)
    closed = world.service.close_alert(alert.id, reason="I saw it.", actor=LOCAL_USER)
    assert not closed.is_open and closed.close_reason == "I saw it."
    assert road.watch().open is None


def test_a_new_release_settles_it(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    world.serving.switch(CLAIMS_LINE_ID, PASSED_VERSION_ID, allow_break=True)
    road.drive(1)
    assert road.watch().open is None
    [closed] = road.watch().earlier
    assert closed.closed_by == THE_APP.name
    assert closed.close_reason == "v4 was released, and is live now."


# The next way back


def test_the_fallback_fails_too_so_the_next_model_is_used(world: World, road: Road) -> None:
    road.bad = {LIVE_VERSION_ID: BROKEN, ROLLBACK_VERSION_ID: BROKEN}
    road.drive(40, until=lambda: world.registry.get(ROLLBACK_VERSION_ID).held)
    found = opened(road)
    assert ways(found) == [
        ("v3", StepBackTo.LAST_GOOD_VERSION, BackStepState.DONE),
        ("v2", StepBackTo.NEXT_MODEL, BackStepState.DONE),
    ]
    assert found.summary == "v2 failed and is held back. Now “Sample: Frontier model” answers."
    assert found.steps[1].passed_over == "The version before this one has failed already."
    held = world.registry.get(ROLLBACK_VERSION_ID).held
    assert held is not None and held.by == THE_APP
    road.drive(5)
    assert world.router.entries[-1].decision.target_id == FRONTIER_TARGET_ID
    [health] = road.watch().versions
    assert health.state is HealthState.HELD_BACK


def test_after_the_last_one_the_app_only_alerts(world: World, road: Road) -> None:
    road.bad = dict.fromkeys((LIVE_VERSION_ID, ROLLBACK_VERSION_ID, FRONTIER_TARGET_ID), BROKEN)
    road.drive(90)
    found = opened(road)
    assert found.state is StepBackState.ALERT_ONLY
    assert ways(found) == [
        ("v3", StepBackTo.LAST_GOOD_VERSION, BackStepState.DONE),
        ("v2", StepBackTo.NEXT_MODEL, BackStepState.DONE),
        ("“Sample: Frontier model”", StepBackTo.NOTHING, BackStepState.FAILED),
    ]
    assert found.steps[-1].problem == "It was the last way back that the app has."
    [alert] = world.alerts(AlertKind.STEPPED_BACK)
    assert "nothing else can take over" in alert.title
    assert len(audited(world, "monitoring.step_back_impossible")) == 1, "said once"


def test_the_last_good_version_was_removed(world: World, road: Road) -> None:
    world.registry.set_status(ROLLBACK_VERSION_ID, VersionStatus.RETIRED, reason="Clean up.")
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    found = opened(road)
    assert ways(found) == [("v3", StepBackTo.NEXT_MODEL, BackStepState.DONE)]
    assert found.steps[0].passed_over == "No earlier version of this model line can take over."
    assert world.registry.get(LIVE_VERSION_ID).held is not None


def test_the_last_good_version_does_not_load(world: World, road: Road) -> None:
    world.serving.broken = {ROLLBACK_VERSION_ID}
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    found = opened(road)
    assert ways(found) == [
        ("v3", StepBackTo.LAST_GOOD_VERSION, BackStepState.FAILED),
        ("v3", StepBackTo.NEXT_MODEL, BackStepState.DONE),
    ]
    assert found.steps[0].problem == "v2 could not take over. Sample: this version does not load."
    assert found.steps[1].passed_over == found.steps[0].problem


def test_a_switch_that_is_refused_goes_on_with_the_next_model(world: World, road: Road) -> None:
    world.serving.refuses = NO_ROOM
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    assert "2.0 GB are free" in (opened(road).steps[0].problem or "")
    assert opened(road).steps[-1].to is StepBackTo.NEXT_MODEL


def test_nothing_else_can_answer(world: World, road: Road) -> None:
    """Holding the version back would then stop every answer, also the good ones."""
    world.registry.disallow(ROLLBACK_VERSION_ID)
    world.router.next_models = []
    road.bad[LIVE_VERSION_ID] = (0.6, "router.model_failed")
    road.drive(60)
    found = opened(road)
    assert ways(found) == [("v3", StepBackTo.NOTHING, BackStepState.FAILED)]
    assert "The routing policy has no other model for “claims-triage” of" in (
        found.steps[0].problem or ""
    )
    assert world.registry.get(LIVE_VERSION_ID).held is None
    world.router.next_models = [OPEN_TARGET_ID]
    road.drive(1)
    assert opened(road).steps[-1].to_name == "“Sample: Open model”", "somebody added one"


def test_a_switch_takes_its_time(world: World, road: Road) -> None:
    world.serving.loads = True
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    found = opened(road)
    assert found.state is StepBackState.MOVING
    assert found.summary == "v3 fails, so the app moves the traffic to v2."
    with pytest.raises(ConflictError):
        world.service.step_backs.close(found.id, reason="Stop.", let_answer=False, actor=LOCAL_USER)
    road.drive(4)
    assert len(world.serving.asked) == 1, "asked once"
    world.serving.finish()
    road.drive(1)
    assert opened(road).state is StepBackState.STEPPED_BACK


def test_a_switch_that_takes_too_long(world: World, road: Road) -> None:
    world.serving.loads = True
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    road.drive(16)
    assert ways(opened(road)) == [
        ("v3", StepBackTo.LAST_GOOD_VERSION, BackStepState.FAILED),
        ("v3", StepBackTo.NEXT_MODEL, BackStepState.DONE),
    ]
    assert "within 15 minutes" in (opened(road).steps[0].problem or "")
    world.serving.finish()  # It does start in the end, and that was no person.
    road.drive(2)
    assert opened(road).state is StepBackState.STEPPED_BACK
    assert live(world) == ROLLBACK_VERSION_ID


def test_a_crash_in_the_middle_of_a_step(world: World, road: Road) -> None:
    """The step was stored, and the app closed before it could ask for the switch."""
    road.bad[LIVE_VERSION_ID] = BROKEN
    steps = world.service.step_backs
    steps._take = lambda step: BackStepState.RUNNING  # type: ignore[method-assign]
    road.drive(30, until=lambda: road.watch().open)
    assert opened(road).state is StepBackState.MOVING
    assert world.serving.asked == []
    world.new_service()
    road.drive(1)
    assert ways(opened(road)) == [("v3", StepBackTo.LAST_GOOD_VERSION, BackStepState.DONE)]


def test_a_crash_before_the_alert(world: World, road: Road) -> None:
    """The app says once that nothing else can answer. A stop at that moment must not hide it."""
    world.registry.disallow(ROLLBACK_VERSION_ID)
    world.router.next_models = []
    lost = lose_first_alert(world.service.alert_book, AlertKind.STEPPED_BACK)
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    assert lost
    assert ways(opened(road)) == [("v3", StepBackTo.NOTHING, BackStepState.FAILED)]
    assert len(world.alerts(AlertKind.STEPPED_BACK)) == 1


# Held back, and let go by a person


@pytest.fixture
def held(world: World, road: Road) -> StepBack:
    world.registry.disallow(ROLLBACK_VERSION_ID)
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    road.bad.clear()
    road.breakers.clear()
    return opened(road)


def test_a_person_lets_it_answer_again(world: World, road: Road, held: StepBack) -> None:
    road.drive(3)
    world.service.step_backs.close(
        held.id, reason="The disk was full.", let_answer=True, actor=LOCAL_USER
    )
    assert world.registry.get(LIVE_VERSION_ID).held is None
    road.drive(15)
    assert road.watch().open is None, "what was seen before does not count again"
    assert world.router.entries[-1].version_id == LIVE_VERSION_ID
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    assert opened(road).id != held.id


def test_closed_without_letting_it_answer(world: World, road: Road, held: StepBack) -> None:
    world.service.step_backs.close(held.id, reason="Seen.", let_answer=False, actor=LOCAL_USER)
    road.drive(15)
    assert world.registry.get(LIVE_VERSION_ID).held is not None
    watch = world.watch()
    assert watch.state is WatchState.NEEDS_ATTENTION
    assert watch.reason.startswith("v3 is held back")
    world.tick()
    assert world.alerts(AlertKind.MAY_NOT_SERVE) == [], "it answers nobody"


def test_let_go_on_the_page_of_the_version(world: World, road: Road, held: StepBack) -> None:
    world.registry.let_answer(LIVE_VERSION_ID, reason="It was the network.")
    road.drive(1)
    [closed] = road.watch().earlier
    assert closed.close_reason == "Somebody let v3 answer again."


# The cause


def test_the_computer_and_not_the_version(world: World, road: Road) -> None:
    """The live version of another model line fails in the same minutes."""
    other = world.second_line()
    world.registry._update(other.id, status_changed_at=world.clock.now - timedelta(hours=1))
    world.router.next_models = [FRONTIER_TARGET_ID]
    target = replace(
        world.router.targets[LIVE_VERSION_ID],
        id=other.id,
        version_id=other.id,
        line_id=FRAUD_LINE_ID,
    )
    world.router.targets[other.id] = target

    def both_lines() -> bool:
        for entry in list(world.router.entries)[-5:]:
            if entry.at >= world.clock.now - timedelta(seconds=30):
                candidates = tuple(
                    replace(it, target_id=other.id, version_id=other.id)
                    if it.version_id == LIVE_VERSION_ID
                    else it
                    for it in entry.decision.candidates
                )
                world.router.log(
                    replace(
                        entry,
                        id=new_id(),
                        decision=replace(entry.decision, candidates=candidates),
                    )
                )
        return road.watch().open is not None

    road.bad[LIVE_VERSION_ID] = (1.0, "router.model_unreachable")
    road.drive(30, until=both_lines)
    [step] = opened(road).steps
    assert step.cause is FailureCause.COMPUTER
    assert step.cause_detail.startswith("Sample: Fraud flags, v1 fails at the same time.")
    assert step.to is StepBackTo.NEXT_MODEL
    assert step.passed_over == (
        "An earlier version would run on the same computer, and fail as well."
    )


def test_a_model_server_that_cannot_be_reached(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = (1.0, "router.model_unreachable")
    road.drive(30, until=lambda: road.watch().open)
    [step] = opened(road).steps
    assert step.cause is FailureCause.SERVER
    assert "could not be reached" in step.cause_detail


def test_a_model_server_that_stopped_for_good(world: World, road: Road) -> None:
    world.serving.break_down("The GPU has no free memory left.")
    road.a_minute = 0
    assert road.drive(30, until=lambda: road.watch().open) <= 3, "no request is needed for this"
    [step] = opened(road).steps
    assert (step.rule, step.cause) == (FailureRule.NOT_RUNNING, FailureCause.SERVER)
    assert "The GPU has no free memory left." in step.cause_detail
    assert live(world) == ROLLBACK_VERSION_ID


def test_a_live_version_that_nothing_runs(world: World, road: Road) -> None:
    world.serving.lose()
    road.drive(30, until=lambda: road.watch().open)
    assert opened(road).steps[0].rule is FailureRule.NOT_RUNNING


def test_a_model_server_that_starts_again_by_itself(world: World, road: Road) -> None:
    route = world.serving.lines[CLAIMS_LINE_ID]
    for _ in range(4):
        world.serving.break_down("It crashed.")
        road.drive(1)
        world.serving.lines[CLAIMS_LINE_ID] = route
        world.serving.servers[route.endpoint.id] = route.endpoint
        road.drive(5)
    assert road.watch().open is None


def test_too_many_requests_at_once(world: World, road: Road) -> None:
    """Another version on the same computer would get as many, so nothing moves."""
    road.bad[LIVE_VERSION_ID] = (0.8, "router.model_busy")
    road.drive(30, until=lambda: road.watch().open)
    [step] = opened(road).steps
    assert (step.cause, step.to) == (FailureCause.LOAD, StepBackTo.NOTHING)
    assert live(world) == LIVE_VERSION_ID


# Slow answers


def test_slow_answers_count_only_with_a_limit(world: World, road: Road) -> None:
    road.seconds[LIVE_VERSION_ID] = 9.0
    road.drive(30)
    assert road.watch().open is None
    [health] = road.watch().versions
    assert health.p95_seconds == 9.0
    world.service.step_backs.set_rules(
        CLAIMS_LINE_ID, StepBackRules(slowest_seconds=5.0), actor=LOCAL_USER
    )
    road.drive(1)
    [step] = opened(road).steps
    assert step.rule is FailureRule.LATENCY
    assert "5 of 100 answers took 9.0 seconds or longer" in step.reason


# Worse answers


def bad_check(world: World, *parts: Part) -> None:
    check = world.check(*parts)
    assert check.state is CheckState.WORSE


def test_two_bad_tests_in_a_row(world: World, road: Road) -> None:
    world.released_with(*GOOD)
    bad_check(world, Part("Motor", 55), Part("Travel", 90))
    road.drive(1)
    assert road.watch().open is None, "one bad test can be chance"
    [waiting, _] = world.checks()
    assert waiting.state is CheckState.WAITING, "a second one starts at once"
    world.tick()
    world.evaluation.finish_all()
    world.tick()
    road.drive(1)
    [step] = opened(road).steps
    assert (step.rule, step.cause) == (FailureRule.QUALITY, FailureCause.VERSION)
    assert "Of “Motor”, 55.0% are right now. At the start it was 90.0%." in step.reason
    assert "not the network" in step.cause_detail
    assert live(world) == ROLLBACK_VERSION_ID


def test_one_bad_test_and_a_good_one(world: World, road: Road) -> None:
    world.released_with(*GOOD)
    bad_check(world, Part("Motor", 55), Part("Travel", 90))
    road.drive(1)
    world.tick()
    world.evaluation.results[LIVE_VERSION_ID] = GOOD
    world.evaluation.finish_all()
    world.tick()
    road.drive(5)
    assert road.watch().open is None
    assert len(world.checks()) == 2


def test_the_second_test_did_not_run(world: World, road: Road) -> None:
    """Then the app does not ask again and again. The next test at its set time decides."""
    world.released_with(*GOOD)
    bad_check(world, Part("Motor", 55), Part("Travel", 90))
    world.evaluation.broken = RuntimeError("the judge is away")
    for _ in range(5):
        road.drive(1)
        world.tick()
    assert [it.state for it in world.checks()] == [CheckState.NOT_RUN, CheckState.WORSE]
    assert road.watch().open is None


def test_a_small_drop_is_only_an_alert(world: World, road: Road) -> None:
    world.released_with(Part("Motor", 950, 1000))
    bad_check(world, Part("Motor", 880, 1000))
    road.drive(1)
    assert len(world.checks()) == 1
    assert road.watch().open is None


# Moves in steps


def test_a_new_version_with_a_part_of_the_traffic(world: World, road: Road) -> None:
    take_back_in_registry(world.router, world.registry)
    move = road.add_canary()
    road.a_minute, road.share_of_canary = 60, 0.2
    road.bad[PASSED_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    found = opened(road)
    assert ways(found) == [("v4", StepBackTo.BEFORE_THE_MOVE, BackStepState.DONE)]
    assert found.summary == "v4 failed. Now Sample: Claims triage v3 answers."
    assert world.router.get_rollout(move.id).state == "taken_back"
    assert live(world) == LIVE_VERSION_ID, "the live version is fine"
    assert world.registry.get(PASSED_VERSION_ID).status is VersionStatus.CANDIDATE
    road.drive(10)
    assert opened(road).id == found.id, "a person has to look"


# Nobody can see it


def test_an_alert_when_the_requests_cannot_be_counted(world: World, road: Road) -> None:
    gateway = world.router.gateway
    world.router.gateway = replace(
        gateway, state=GatewayState.FAILED, reason="Its program stopped.", next_step="Start it."
    )
    road.a_minute = 0
    road.drive(5)
    watch = road.watch()
    assert watch.problem == "The gateway does not run. Its program stopped."
    assert watch.next_step == "Start it."
    assert world.alerts(AlertKind.FAILURES_NOT_SEEN) == []
    road.drive(20)
    [alert] = world.alerts(AlertKind.FAILURES_NOT_SEEN)
    assert alert.count == 1 and "Its program stopped." in alert.detail
    world.router.gateway = gateway
    road.drive(1)
    assert world.alerts(AlertKind.FAILURES_NOT_SEEN) == []
    assert road.watch().problem is None


def test_an_error_of_the_app_is_an_alert_too(world: World, road: Road) -> None:
    world.router.broken = RuntimeError("the log cannot be read")
    road.a_minute = 0
    road.drive(11)
    [alert] = world.alerts(AlertKind.FAILURES_NOT_SEEN)
    assert "The app had an error." in alert.detail


def test_the_alert_ends_when_no_version_is_live(world: World, road: Road) -> None:
    world.router.broken = RuntimeError("the log cannot be read")
    road.a_minute = 0
    road.drive(11)
    world.registry.set_status(LIVE_VERSION_ID, VersionStatus.ROLLBACK_TARGET, reason="Down.")
    road.drive(1)
    assert world.alerts(AlertKind.FAILURES_NOT_SEEN) == []
    assert road.watch().versions == ()


def test_the_page_says_when_the_app_stopped_looking(world: World, road: Road) -> None:
    world.clock.go(minutes=10)
    assert road.watch().problem == "The app has stopped looking at the live versions."


# The rules


def test_turned_off_it_only_alerts(world: World, road: Road) -> None:
    steps = world.service.step_backs
    with pytest.raises(StepBackRulesNotValidError):
        steps.set_rules(CLAIMS_LINE_ID, StepBackRules(is_on=False), actor=LOCAL_USER)
    steps.set_rules(
        CLAIMS_LINE_ID, StepBackRules(is_on=False, off_reason="We watch it."), actor=LOCAL_USER
    )
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30)
    assert ways(opened(road)) == [("v3", StepBackTo.NOTHING, BackStepState.FAILED)]
    assert opened(road).steps[0].problem == "Somebody turned the step back off: We watch it."
    assert live(world) == LIVE_VERSION_ID
    assert world.serving.asked == []


@pytest.mark.parametrize(
    "change",
    [
        {"minutes": 1},
        {"minutes": 5000},
        {"fewest_requests": 2},
        {"most_errors": 0.0},
        {"most_errors": 1.0},
        {"slowest_seconds": 0.0},
        {"quality_drop": 0.01},
    ],
)
def test_rules_that_make_no_sense(world: World, change: dict[str, float]) -> None:
    rules = replace(StepBackRules(), **change)  # type: ignore[arg-type]
    with pytest.raises(StepBackRulesNotValidError) as error:
        world.service.step_backs.set_rules(CLAIMS_LINE_ID, rules, actor=LOCAL_USER)
    assert error.value.next_step


def test_a_change_of_the_rules_is_in_the_activity_log(world: World) -> None:
    rules = StepBackRules(minutes=5, most_errors=0.4, slowest_seconds=2.5)
    world.service.step_backs.set_rules(CLAIMS_LINE_ID, rules, actor=LOCAL_USER)
    assert world.service.step_back(CLAIMS_LINE_ID).rules == rules
    [details] = audited(world, "monitoring.step_back_rules_changed")
    assert (details["minutes"], details["most_errors"]) == (5, "0.4")


def test_everything_goes_with_the_model_line(world: World, road: Road) -> None:
    road.bad[LIVE_VERSION_ID] = BROKEN
    road.drive(30, until=lambda: road.watch().open)
    assert world.service.count_for(CLAIMS_LINE_ID)["steps back"] == 1
    world.service.delete_line(CLAIMS_LINE_ID)
    assert world.service.count_for(CLAIMS_LINE_ID)["steps back"] == 0
    assert road.watch().open is None

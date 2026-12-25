"""When live versions are checked, and what is said about it. The clock is moved by hand."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import (
    Rule,
    RuleResult,
    RuleStatus,
    SubjectNotUsableError,
    TestSetNotFoundError,
)
from nx_engine.contracts.monitoring import (
    AlertKind,
    CheckEvery,
    CheckState,
    LineNotWatchedError,
    NothingToCheckError,
    ScheduleNotValidError,
    StartKind,
    Trend,
    WatchSchedule,
    WatchState,
)
from nx_engine.contracts.projects import LineArchivedError, Outcome, Stage, TriggerKind
from nx_engine.contracts.registry import NodeKind, TraceGap, VersionStatus
from nx_engine.core.errors import AppError, InvalidError
from nx_engine.core.events import Event
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, SMALL_TEST_SET_ID
from nx_engine.fakes.projects import (
    ARCHIVED_LINE_ID,
    CLAIMS_LINE_ID,
    FRAUD_LINE_ID,
    SERVICE_LINE_ID,
)
from nx_engine.fakes.registry import LIVE_VERSION_ID, PASSED_VERSION_ID

from .support import GOOD, NOON, Part, World

TOMORROW_AT_TWO = datetime(2026, 12, 2, 2, 0, tzinfo=UTC)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    world = World(tmp_path / "test.db")
    yield world
    world.database.close()


@pytest.fixture
def watched(world: World) -> World:
    """The app has run for a moment, so the live version has a schedule."""
    world.tick()
    return world


# The next check is always visible, with its time


def test_a_line_gets_a_schedule_by_itself_when_a_version_is_live(watched: World) -> None:
    watch = watched.watch()
    assert watch.next_check_at == TOMORROW_AT_TWO
    assert watch.schedule == WatchSchedule()
    assert watch.live_versions == ("v3",)
    assert (watch.state, watch.last) == (WatchState.NOT_CHECKED_YET, None)
    assert "monitoring.schedule_changed" in watched.security.audit.actions()


def test_the_next_check_is_visible_even_before_the_first_tick(world: World) -> None:
    assert world.watch().next_check_at == TOMORROW_AT_TWO


def test_a_line_without_a_live_version_says_so(watched: World) -> None:
    watch = watched.watch(FRAUD_LINE_ID)
    assert (watch.state, watch.next_check_at) == (WatchState.NO_LIVE_VERSION, None)
    assert watch.reason == "No version answers real users."


def test_every_line_is_in_the_list_and_archived_ones_are_not(watched: World) -> None:
    lines = [it.line_id for it in watched.service.list_watches()]
    assert set(lines) == {CLAIMS_LINE_ID, FRAUD_LINE_ID, SERVICE_LINE_ID}
    assert ARCHIVED_LINE_ID not in lines


def test_an_unknown_line(world: World) -> None:
    with pytest.raises(LineNotWatchedError):
        world.watch("no-such-line")


def test_a_check_starts_at_its_time_and_the_next_one_is_shown_at_once(watched: World) -> None:
    watched.clock.now = TOMORROW_AT_TWO - timedelta(seconds=1)
    watched.tick()
    assert watched.checks() == []
    watched.clock.go(seconds=30)
    watched.tick()
    [check] = watched.checks()
    assert (check.state, check.is_late, check.due_at) == (
        CheckState.RUNNING,
        False,
        TOMORROW_AT_TWO,
    )
    assert watched.watch().next_check_at == TOMORROW_AT_TWO + timedelta(days=1)
    watched.evaluation.finish_all()
    watched.tick()
    [check] = watched.checks()
    assert check.state is CheckState.FINE
    assert watched.watch().state is WatchState.FINE


def test_a_new_schedule_moves_the_next_check(watched: World) -> None:
    watch = watched.every(WatchSchedule(every=CheckEvery.HOUR))
    assert watch.next_check_at == NOON + timedelta(hours=1)
    watched.run_for(61)
    assert len(watched.checks()) == 1


def test_checks_can_be_turned_off_only_with_a_reason_that_stays_visible(watched: World) -> None:
    with pytest.raises(ScheduleNotValidError):
        watched.every(WatchSchedule(is_on=False))
    watch = watched.every(WatchSchedule(is_on=False, off_reason="The server moves."))
    assert (watch.state, watch.next_check_at) == (WatchState.OFF, None)
    assert "The server moves." in watch.reason
    watched.clock.go(days=3)
    watched.tick()
    assert watched.checks() == []
    watch = watched.every(WatchSchedule(off_reason="The server moves."))
    assert (watch.state, watch.schedule.off_reason) == (WatchState.NOT_CHECKED_YET, None)
    assert watch.next_check_at is not None


def test_a_schedule_of_an_archived_line_cannot_change(watched: World) -> None:
    with pytest.raises(LineArchivedError):
        watched.every(WatchSchedule(), ARCHIVED_LINE_ID)


def test_a_clock_that_was_wrong_does_not_leave_the_next_check_far_away(world: World) -> None:
    world.clock.now = NOON + timedelta(days=400)
    world.tick()
    world.clock.now = NOON
    world.tick()
    assert world.watch().next_check_at == TOMORROW_AT_TWO


# The computer was off


def test_a_missed_check_runs_once_at_the_next_start_and_is_marked_late(watched: World) -> None:
    watched.clock.go(days=5)
    watched.new_service()
    watched.tick()
    [check] = watched.checks()
    assert (check.state, check.is_late, check.due_at) == (CheckState.RUNNING, True, TOMORROW_AT_TWO)
    watched.evaluation.finish_all()
    watched.run_for(5)
    assert len(watched.checks()) == 1
    assert watched.checks()[0].is_late
    assert watched.watch().next_check_at == datetime(2026, 12, 7, 2, 0, tzinfo=UTC)


def test_a_check_goes_on_after_a_restart_and_starts_no_second_run(watched: World) -> None:
    watched.clock.now = TOMORROW_AT_TWO
    watched.tick()
    watched.new_service()
    watched.tick()
    assert len(watched.evaluation.started) == 1
    watched.evaluation.finish_all()
    watched.tick()
    assert [it.state for it in watched.checks()] == [CheckState.FINE]


def test_a_crash_right_after_the_start_of_the_run_starts_no_second_one(watched: World) -> None:
    watched.service.check_now(CLAIMS_LINE_ID)
    [check] = watched.checks()
    watched.service._start_run(watched.service._next_check())  # type: ignore[arg-type]
    watched.new_service()
    watched.tick()
    assert len(watched.evaluation.started) == 1
    assert watched.service.get_check(check.id).run_id == watched.evaluation.started[0].id


# Two at once


def test_two_lines_that_are_due_at_once_are_checked_one_after_the_other(watched: World) -> None:
    other = watched.second_line()
    watched.tick()
    watched.clock.now = TOMORROW_AT_TWO
    watched.tick()
    assert len(watched.evaluation.open_runs) == 1
    states = [it.state for line in (CLAIMS_LINE_ID, FRAUD_LINE_ID) for it in watched.checks(line)]
    assert sorted(states) == [CheckState.RUNNING, CheckState.WAITING]
    watched.clock.go(minutes=3)
    watched.tick()
    assert len(watched.evaluation.started) == 1
    watched.evaluation.finish_all()
    watched.tick()
    assert len(watched.evaluation.started) == 2
    assert len(watched.evaluation.open_runs) == 1
    watched.evaluation.finish_all()
    watched.tick()
    versions = {run.subject.version_id for run in watched.evaluation.started}
    assert versions == {LIVE_VERSION_ID, other.id}
    assert watched.watch(FRAUD_LINE_ID).state is WatchState.FINE


def test_a_canary_is_checked_as_well(watched: World) -> None:
    watched.registry.set_status(
        PASSED_VERSION_ID, VersionStatus.CANARY, reason="Try it.", traffic_percent=10
    )
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    watched.evaluation.finish_all()
    watched.tick()
    # One of two was checked, and that is not yet "fine".
    assert watched.alerts() == []
    assert watched.watch().state is WatchState.NOT_CHECKED_YET
    watched.evaluation.finish_all()
    watched.tick()
    assert watched.watch().state is WatchState.FINE


def test_a_version_that_left_service_before_its_turn_is_skipped(watched: World) -> None:
    watched.second_line()
    watched.service.check_now(FRAUD_LINE_ID)
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    watched.go_back()
    watched.evaluation.finish_all()
    watched.tick()
    [check] = watched.checks()
    assert check.state is CheckState.SKIPPED
    assert check.reason == "v3 did not answer real users any more."
    assert watched.alerts() == []
    assert watched.watch().state is WatchState.NOT_CHECKED_YET


# A check that did not start, stopped or timed out


def test_a_check_that_did_not_start_gives_an_alert(watched: World) -> None:
    watched.evaluation.broken = SubjectNotUsableError("The model server does not answer.")
    watched.clock.now = TOMORROW_AT_TWO
    watched.tick()
    [check] = watched.checks()
    assert (check.state, check.reason) == (CheckState.NOT_RUN, "The model server does not answer.")
    [alert] = watched.alerts()
    assert alert.kind is AlertKind.NOT_RUN
    assert alert.title.endswith("v3 did not run")
    assert alert.detail == "The model server does not answer."
    assert alert.next_step
    assert watched.watch().state is WatchState.NEEDS_ATTENTION


def test_an_error_of_the_app_gives_an_alert_without_its_inner_words(watched: World) -> None:
    watched.evaluation.broken = RuntimeError("/home/somebody/secret")
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    [alert] = watched.alerts()
    assert "secret" not in alert.detail
    assert "The app had an error" in alert.detail


def test_a_check_that_stopped_gives_an_alert(watched: World) -> None:
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    [run] = watched.evaluation.started
    watched.evaluation.finish(run.id, failure_reason="The graphics card ran out of memory.")
    watched.tick()
    [alert] = watched.alerts()
    assert (alert.kind, alert.detail) == (
        AlertKind.NOT_RUN,
        "The graphics card ran out of memory.",
    )


def test_a_run_that_somebody_stopped_gives_an_alert(watched: World) -> None:
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    watched.evaluation.cancel_run(watched.evaluation.started[0].id)
    watched.tick()
    assert [it.kind for it in watched.alerts()] == [AlertKind.NOT_RUN]


def test_a_run_that_was_deleted_gives_an_alert(watched: World) -> None:
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    watched.evaluation.runs.clear()
    watched.tick()
    assert [it.kind for it in watched.alerts()] == [AlertKind.NOT_RUN]


def test_a_check_that_takes_too_long_is_stopped_and_gives_an_alert(watched: World) -> None:
    watched.every(WatchSchedule(time_limit_minutes=30))
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    watched.run_for(30)
    assert watched.checks()[0].state is CheckState.RUNNING
    watched.run_for(1)
    [check] = watched.checks()
    assert check.state is CheckState.NOT_RUN
    assert "longer than 30 minutes" in (check.reason or "")
    assert watched.evaluation.open_runs == []
    assert [it.kind for it in watched.alerts()] == [AlertKind.NOT_RUN]


def test_the_time_in_which_the_computer_slept_does_not_count(watched: World) -> None:
    watched.every(WatchSchedule(time_limit_minutes=30))
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    watched.clock.go(hours=9)
    watched.tick()
    assert watched.checks()[0].state is CheckState.RUNNING


def test_a_line_without_a_test_set_gives_an_alert(watched: World) -> None:
    watched.evaluation.test_sets.clear()
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    [alert] = watched.alerts()
    assert (alert.kind, alert.detail) == (AlertKind.NOT_RUN, "This model line has no test set.")


def test_a_result_that_cannot_be_compared_with_the_limits_is_not_fine(watched: World) -> None:
    watched.released_with(Part("Motor", 294, 300))
    watched.evaluation.no_limits = SubjectNotUsableError("The policy cannot be read.")
    check = watched.check(Part("Motor", 294, 300))
    assert check.state is CheckState.NOT_RUN
    assert (check.reason or "").endswith("with the limits. The policy cannot be read.")
    assert check.parts[0].change == 0
    # A clear drop is seen without the limits, too.
    assert watched.check(Part("Motor", 200, 300)).state is CheckState.WORSE


def test_a_clockwork_that_stopped_is_seen(watched: World) -> None:
    watched.check(*GOOD)
    assert watched.watch().state is WatchState.FINE
    watched.clock.go(minutes=6)
    watch = watched.watch()
    assert (watch.state, watch.reason) == (
        WatchState.OVERDUE,
        "The app has stopped checking. Restart it.",
    )
    watched.tick()
    assert watched.watch().state is WatchState.FINE


def test_a_line_that_cannot_be_read_gives_one_alert_and_holds_up_no_other(
    watched: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    watched.second_line()
    watched.tick()
    read = watched.registry.list_versions

    def broken(line_id: str, **more: object) -> object:
        if line_id == CLAIMS_LINE_ID:
            raise RuntimeError("the table is damaged")
        return read(line_id, **more)  # type: ignore[arg-type]

    monkeypatch.setattr(watched.registry, "list_versions", broken)
    watched.clock.now = TOMORROW_AT_TWO
    for _ in range(10):
        watched.clock.go(seconds=30)
        watched.tick()
    assert len(watched.checks(FRAUD_LINE_ID)) == 1
    [alert] = watched.alerts()
    assert (alert.kind, alert.count) == (AlertKind.NOT_RUN, 1)
    monkeypatch.undo()
    watched.tick()
    assert watched.alerts() == []


# Worse


def test_a_part_below_the_limit_gives_an_alert_that_names_it(watched: World) -> None:
    watched.released_with(*GOOD)
    check = watched.check(Part("Motor", 90), Part("Travel", 71))
    assert (check.state, check.start_kind) == (CheckState.WORSE, StartKind.RELEASE)
    assert [(it.slice, it.key) for it in check.findings] == [
        ("Travel", "limit:slice_floor:Travel"),
        (None, "drop:"),
    ][: len(check.findings)]
    [alert] = watched.alerts()
    assert (alert.kind, alert.version_id, alert.check_id) == (
        AlertKind.WORSE,
        LIVE_VERSION_ID,
        check.id,
    )
    assert alert.title.endswith("v3 got worse")
    assert "“Travel” passes at least 80%" in alert.detail
    assert "71 of 100" in alert.detail
    assert "Motor" not in alert.detail


def test_a_clear_drop_above_the_limit_gives_an_alert(watched: World) -> None:
    watched.released_with(Part("Motor", 294, 300), Part("Travel", 294, 300))
    check = watched.check(Part("Motor", 294, 300), Part("Travel", 255, 300))
    assert check.state is CheckState.WORSE
    assert [it.slice for it in check.findings] == [None, "Travel"]
    assert "85.0% of 300 cases are right now. At the start it was 98.0%." in {
        it.detail for it in check.findings
    }


def test_a_change_inside_the_uncertainty_is_shown_as_a_trend_without_an_alert(
    watched: World,
) -> None:
    watched.released_with(*GOOD)
    check = watched.check(Part("Motor", 86), Part("Travel", 91))
    assert check.state is CheckState.FINE
    motor = next(it for it in check.parts if it.name == "Motor")
    assert motor.trend is Trend.NO_CLEAR_CHANGE
    assert motor.change == pytest.approx(-0.04)
    assert motor.change_low is not None and motor.change_high is not None
    assert motor.change_low < 0 < motor.change_high
    assert watched.alerts() == []
    assert watched.watch().state is WatchState.FINE


def test_the_first_check_of_a_version_that_was_never_tested_is_the_start(watched: World) -> None:
    first = watched.check(*GOOD)
    assert (first.is_start, first.start_kind) == (True, StartKind.FIRST_CHECK)
    second = watched.check(*GOOD)
    assert (second.is_start, second.start_kind) == (False, StartKind.FIRST_CHECK)
    assert second.parts[0].change == 0


def test_a_bad_first_result_is_never_the_start(watched: World) -> None:
    check = watched.check(Part("Motor", 40))
    assert (check.state, check.is_start) == (CheckState.WORSE, False)
    later = watched.check(Part("Motor", 90))
    assert (later.state, later.is_start) == (CheckState.FINE, True)


def test_a_test_set_that_changed_gives_a_new_start(watched: World) -> None:
    watched.released_with(Part("Motor", 294, 300))
    assert watched.check(Part("Motor", 294, 300)).start_kind is StartKind.RELEASE
    watched.change_test_set()
    # Harder cases: this would be a clear drop against the result at release.
    changed = watched.check(Part("Motor", 252, 300))
    assert (changed.state, changed.is_start) == (CheckState.FINE, True)
    assert changed.start_kind is StartKind.NEW_TEST_SET
    assert changed.parts[0].change is None
    worse = watched.check(Part("Motor", 210, 300))
    assert worse.state is CheckState.WORSE
    assert worse.start_kind is StartKind.NEW_TEST_SET


def test_a_test_set_that_changed_before_the_first_check_gives_a_new_start(watched: World) -> None:
    watched.released_with(Part("Motor", 294, 300))
    watched.change_test_set()
    check = watched.check(Part("Motor", 252, 300))
    assert (check.start_kind, check.is_start) == (StartKind.NEW_TEST_SET, True)


def test_the_test_set_of_the_release_is_used_until_somebody_chooses_another(watched: World) -> None:
    watched.released_with(*GOOD)
    assert watched.check().test_set_id == CLAIMS_TEST_SET_ID
    watched.every(WatchSchedule(test_set_id=SMALL_TEST_SET_ID))
    assert watched.check().test_set_id == SMALL_TEST_SET_ID


def test_a_test_set_that_does_not_exist_cannot_be_chosen(watched: World) -> None:
    with pytest.raises(TestSetNotFoundError):
        watched.every(WatchSchedule(test_set_id="nothing"))


# The judge


def test_answers_that_the_judge_did_not_give_are_not_passed_and_not_worse(watched: World) -> None:
    watched.released_with(*GOOD)
    check = watched.check(Part("Motor", 60, errors=35), Part("Travel", 60, errors=35))
    assert check.state is CheckState.NOT_RUN
    assert "70 of 200 cases ended in an error" in (check.reason or "")
    assert [it.kind for it in watched.alerts()] == [AlertKind.NOT_RUN]


def test_a_model_that_is_worse_even_without_the_errors_is_worse(watched: World) -> None:
    watched.released_with(*GOOD)
    check = watched.check(Part("Motor", 50, errors=5), Part("Travel", 90))
    assert check.state is CheckState.WORSE
    assert [it.kind for it in watched.alerts()] == [AlertKind.WORSE]


def test_a_judge_that_nobody_can_trust_gives_no_result(watched: World) -> None:
    watched.evaluation.more_rules = (
        RuleResult(
            rule=Rule.JUDGE_CHECKED,
            status=RuleStatus.FAILED,
            title="The judge agrees with people",
            detail="It agreed in 40% of the cases.",
        ),
    )
    check = watched.check(*GOOD)
    assert check.state is CheckState.NOT_RUN
    assert "judge cannot be trusted" in (check.reason or "")


# One alert for one problem


def test_the_same_problem_every_hour_is_one_alert_with_a_count(watched: World) -> None:
    watched.every(WatchSchedule(every=CheckEvery.HOUR))
    watched.evaluation.broken = SubjectNotUsableError("The model server does not answer.")
    for _ in range(5):
        watched.clock.go(hours=1)
        watched.tick()
    assert len(watched.checks()) == 5
    [alert] = watched.alerts()
    assert (alert.count, alert.first_at) == (5, NOON + timedelta(hours=1))
    assert alert.last_at == NOON + timedelta(hours=5)
    told = [data for topic, data in watched.events if topic == "monitoring.alert"]
    assert len(told) == 1


def test_worse_and_did_not_run_are_two_alerts(watched: World) -> None:
    watched.check(Part("Motor", 40))
    watched.evaluation.broken = SubjectNotUsableError("The model server does not answer.")
    watched.service.check_now(CLAIMS_LINE_ID)
    watched.tick()
    assert {it.kind for it in watched.alerts()} == {AlertKind.WORSE, AlertKind.NOT_RUN}


def test_a_later_check_that_is_fine_closes_both(watched: World) -> None:
    test_worse_and_did_not_run_are_two_alerts(watched)
    watched.evaluation.broken = None
    watched.check(*GOOD)
    assert watched.alerts() == []
    closed = watched.service.alerts(only_open=False)
    assert {it.close_reason for it in closed} == {"A later check was fine."}


def test_an_alert_is_shown_again_only_for_something_new(watched: World) -> None:
    book = watched.service.alert_book
    watched.released_with(*GOOD)
    watched.check(Part("Motor", 90), Part("Travel", 71))
    [alert] = book.not_shown()
    book.mark_shown([alert.id])
    watched.check(Part("Motor", 90), Part("Travel", 71))
    assert book.not_shown() == []
    watched.check(Part("Motor", 71), Part("Travel", 71))
    [again] = book.not_shown()
    assert (again.id, again.count) == (alert.id, 3)


def test_an_alert_is_closed_with_a_reason_and_the_line_is_not_fine_then(watched: World) -> None:
    watched.check(Part("Motor", 40))
    [alert] = watched.alerts()
    with pytest.raises(InvalidError):
        watched.service.alert_book.close(alert.id, reason=" ")
    closed = watched.service.alert_book.close(alert.id, reason="We know it.")
    assert (closed.is_open, closed.close_reason) == (False, "We know it.")
    watch = watched.watch()
    assert watch.state is WatchState.NEEDS_ATTENTION
    assert "somebody closed the alert" in watch.reason
    watched.check(Part("Motor", 40))
    [new] = watched.alerts()
    assert (new.id != alert.id, new.count) == (True, 1)


def test_an_alert_about_a_version_that_left_service_is_closed(watched: World) -> None:
    watched.check(Part("Motor", 40))
    watched.go_back()
    watched.tick()
    assert watched.alerts() == []


# By hand


def test_a_check_by_hand_twice_is_one_check(watched: World) -> None:
    first = watched.service.check_now(CLAIMS_LINE_ID)
    second = watched.service.check_now(CLAIMS_LINE_ID)
    assert [it.id for it in first] == [it.id for it in second]
    assert first[0].by_hand


def test_a_check_by_hand_wakes_the_clockwork(watched: World) -> None:
    woken: list[bool] = []
    watched.service.wake = lambda: woken.append(True)
    watched.service.check_now(CLAIMS_LINE_ID)
    assert woken == [True]


def test_a_line_without_a_live_version_cannot_be_checked(watched: World) -> None:
    with pytest.raises(NothingToCheckError):
        watched.service.check_now(FRAUD_LINE_ID)


def test_each_check_is_in_the_run_log_and_in_the_activity_log(watched: World) -> None:
    watched.check(Part("Motor", 40))
    entry = watched.projects.entries[-1].event
    assert (entry.stage, entry.trigger.kind, entry.outcome) == (
        Stage.MONITOR,
        TriggerKind.USER,
        Outcome.SUCCEEDED,
    )
    assert entry.summary == "v3 got worse."
    actions = watched.security.audit.actions()
    assert "monitoring.check_ended" in actions
    assert "monitoring.alert_opened" in actions


# Rounds


def test_holes_in_the_trace_give_an_alert_until_they_are_gone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    gap = TraceGap(kind=NodeKind.VERSION, id="v9", reason="v9 has no dataset.", is_error=True)
    whole = world.registry.check_links()
    monkeypatch.setattr(world.registry, "check_links", lambda: replace(whole, gaps=(gap,)))
    world.tick()
    world.run_for(30)
    [alert] = world.alerts(AlertKind.BROKEN_LINKS)
    assert (alert.count, alert.detail, alert.line_id) == (1, "v9 has no dataset.", None)
    monkeypatch.undo()
    world.clock.go(days=1)
    world.tick()
    assert world.alerts(AlertKind.BROKEN_LINKS) == []


def test_a_check_of_the_trace_that_fails_gives_an_alert(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise RuntimeError("the table is damaged")

    monkeypatch.setattr(world.registry, "check_links", broken)
    world.tick()
    [alert] = world.alerts(AlertKind.BROKEN_LINKS)
    assert alert.title == "The check of the trace did not run"


def test_a_live_version_that_may_not_serve_any_more_gives_an_alert(watched: World) -> None:
    watched.registry.disallow(LIVE_VERSION_ID, "Its release ended.")
    watched.run_for(61)
    [alert] = watched.alerts(AlertKind.MAY_NOT_SERVE)
    assert (alert.detail, alert.version_id) == ("Its release ended.", LIVE_VERSION_ID)
    watched.registry.allow(LIVE_VERSION_ID)
    watched.run_for(61)
    assert watched.alerts(AlertKind.MAY_NOT_SERVE) == []


def test_people_who_may_not_see_the_documents_of_a_live_version_give_an_alert(
    watched: World,
) -> None:
    says = "The people in “Sales” can ask the model, and not all of them may see 1 document."
    watched.registry.open_to_too_many(LIVE_VERSION_ID, says)
    watched.run_for(5)
    assert watched.alerts(AlertKind.MAY_NOT_SERVE) == [], "the next round is within the hour"
    watched.service.look_at_releases([audience_event("frozen")])
    watched.run_for(5)
    assert watched.alerts(AlertKind.MAY_NOT_SERVE) == []
    watched.service.look_at_releases(
        [audience_event("frozen"), audience_event("audience_narrowed")]
    )
    watched.run_for(1)
    [alert] = watched.alerts(AlertKind.MAY_NOT_SERVE)
    assert (alert.detail, alert.version_id) == (says, LIVE_VERSION_ID)
    assert alert.title.endswith("answers people who may not see its documents")
    assert watched.registry.can_serve(LIVE_VERSION_ID).allowed, "a person decides, not the app"
    watched.registry.open_to_too_many(LIVE_VERSION_ID, None)
    watched.run_for(61)
    assert watched.alerts(AlertKind.MAY_NOT_SERVE) == []


def audience_event(action: str) -> Event:
    return Event(id=1, topic="datasets.version.changed", at=NOON, data={"action": action})


def test_what_a_line_holds_is_counted_and_deleted(watched: World) -> None:
    watched.check(Part("Motor", 40))
    held = {
        kind: count for kind, count in watched.service.count_for(CLAIMS_LINE_ID).items() if count
    }
    assert held == {"checks": 1, "alerts": 1}
    watched.service.delete_line(CLAIMS_LINE_ID)
    assert sum(watched.service.count_for(CLAIMS_LINE_ID).values()) == 0
    assert "monitoring.line_deleted" in watched.security.audit.actions()


def test_errors_have_a_next_step() -> None:
    for error in (LineNotWatchedError(), NothingToCheckError()):
        assert isinstance(error, AppError)
        assert error.next_step

"""The live traffic of a model line, day by day, with changes that the tests plant."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from nx_engine.contracts.monitoring import (
    AlertKind,
    InputKind,
    LiveSampleNotValidError,
    LiveSampleSettings,
    PointState,
    TrafficKind,
    WatchState,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.projects import LineArchivedError
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.security import LOCAL_USER
from nx_engine.fakes.projects import ARCHIVED_LINE_ID, CLAIMS_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, ROLLBACK_VERSION_ID

from .crowd import Crowd
from .support import World

INPUTS, QUALITY = TrafficKind.INPUTS, TrafficKind.QUALITY
NORMAL = Crowd()
APPEALS = replace(NORMAL, tasks={"claims-triage": 0.5, "claims-status": 0.2, "claims-appeal": 0.3})
WORSE = replace(NORMAL, good=0.60)
CENT = Money.from_decimal("0.01", "USD")
FEW = replace(NORMAL, requests=5, share_at_weekends=1.0)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    world = World(tmp_path / "test.db")
    yield world
    world.database.close()


@pytest.fixture
def started(world: World) -> World:
    """The start of the inputs is measured. No answer is scored, which makes a test faster."""
    world.live_days(7, NORMAL)
    assert world.point(INPUTS).state is PointState.STARTING
    return world


@pytest.fixture
def scored(world: World) -> World:
    """Live answers are scored, and the start of both comparisons is measured."""
    world.score_live_answers()
    world.live_days(7, NORMAL)
    assert world.point(QUALITY).state is PointState.STARTING
    return world


def days_until(world: World, kind: AlertKind, crowd: Crowd, *, most: int = 28) -> int:
    for day in range(1, most + 1):
        world.live_days(1, crowd)
        if world.alerts(kind):
            return day
    raise AssertionError(f"{kind} was not found in {most} days")


# What is found


def test_a_quiet_time_gives_no_alert(scored: World) -> None:
    scored.live_days(28, NORMAL)
    assert scored.point(INPUTS).state is PointState.NO_CLEAR_CHANGE
    assert scored.point(QUALITY).state is PointState.NO_CLEAR_CHANGE
    assert scored.alerts() == []


def test_a_planted_change_in_the_inputs_is_found_and_only_that(scored: World) -> None:
    assert days_until(scored, AlertKind.INPUTS_CHANGED, APPEALS) <= 4
    [alert] = scored.alerts()
    assert "claims-appeal" in alert.detail
    assert "does not say that the answers got worse" in alert.detail
    assert [it.key for it in alert.findings] == ["inputs:task"]
    assert scored.point(QUALITY).state is PointState.NO_CLEAR_CHANGE
    assert scored.watch().state is WatchState.NEEDS_ATTENTION


def test_a_planted_change_in_the_quality_is_found_and_only_that(scored: World) -> None:
    assert days_until(scored, AlertKind.QUALITY_FELL, WORSE) <= 5
    [alert] = scored.alerts()
    assert alert.version_id == LIVE_VERSION_ID
    assert "At the start it was" in alert.detail
    assert scored.point(INPUTS).state is PointState.NO_CLEAR_CHANGE


def test_other_words_are_found_when_the_task_stays_the_same(started: World) -> None:
    storm = replace(NORMAL, topics={"motor": 0.4, "travel": 0.2, "home": 0.1, "storm": 0.3})
    days_until(started, AlertKind.INPUTS_CHANGED, storm)
    point = started.point(INPUTS)
    assert {it.kind for it in point.moves} == {InputKind.WORDS}
    assert {it.label for it in point.moves} & {"storm", "tiles", "roof", "night", "last"}
    assert point.questions == point.size


def test_words_that_can_no_longer_be_read_are_not_named(started: World) -> None:
    storm = replace(NORMAL, topics={"storm": 1.0})
    days_until(started, AlertKind.INPUTS_CHANGED, storm)
    started.stored.kept.clear()
    started.service.live_traffic.expect(
        CLAIMS_LINE_ID,
        [InputKind.TASK],
        started.clock.now + timedelta(days=1),
        "It makes the app compare again",
        actor=LOCAL_USER,
    )
    [move] = started.point().moves
    assert move.label == "a word that cannot be shown any more"
    assert started.point().reason.startswith("A word that cannot be shown any more is in ")


def test_other_lengths_and_other_agents_are_found(started: World) -> None:
    other = replace(NORMAL, tokens=900.0, agents={"new-agent": 1.0})
    days_until(started, AlertKind.INPUTS_CHANGED, other)
    started.live_days(3, other)
    kinds = {it.kind for it in started.point(INPUTS).moves}
    assert kinds == {InputKind.LENGTH, InputKind.AGENT}


def test_a_weekend_is_no_change(world: World) -> None:
    """At the weekend another agent sends most requests. Each comparison takes whole weeks."""
    world.live_days(28, NORMAL)
    assert {it.state for it in world.service.points(CLAIMS_LINE_ID, INPUTS)[:21]} == {
        PointState.NO_CLEAR_CHANGE
    }


def test_the_alert_ends_when_it_is_as_before(started: World) -> None:
    days_until(started, AlertKind.INPUTS_CHANGED, APPEALS)
    started.live_days(9, NORMAL)
    assert started.alerts() == []
    [closed] = started.service.alerts(only_open=False)
    assert closed.close_reason == "People ask the same as at the start again."


def test_one_change_has_one_alert_that_counts_the_days(started: World) -> None:
    days_until(started, AlertKind.INPUTS_CHANGED, APPEALS)
    started.live_days(3, APPEALS)
    [alert] = started.alerts(AlertKind.INPUTS_CHANGED)
    assert alert.count == 4
    started.clock.go(hours=3)
    started.look()
    assert started.alerts(AlertKind.INPUTS_CHANGED)[0].count == 4, "a day counts once"


# Sample sizes and little traffic


def test_each_point_shows_its_sample_size(scored: World) -> None:
    scored.live_days(3, NORMAL)
    for kind in TrafficKind:
        points = scored.service.points(CLAIMS_LINE_ID, kind)
        assert len(points) == 10
        assert all(point.size > 0 for point in points)
    newest = scored.point(QUALITY)
    assert newest.size == 7 * LiveSampleSettings().most_a_day
    assert newest.good <= newest.size
    assert newest.rate == newest.good / newest.size
    assert newest.low is not None and newest.high is not None
    assert newest.low < newest.rate < newest.high


def test_little_traffic_takes_longer_periods(world: World) -> None:
    world.live_days(27, FEW)
    assert world.point().state is PointState.STARTING
    assert "so far" in world.point().reason
    world.live_days(2, FEW)
    start = world.service.traffic(CLAIMS_LINE_ID).inputs_start
    assert start is not None and start.until is not None
    assert start.until - start.since == timedelta(days=28)
    world.live_days(5, FEW)
    point = world.point()
    assert (point.until - point.since, point.size) == (timedelta(days=28), 140)
    assert point.state is PointState.NO_CLEAR_CHANGE


def test_too_little_traffic_is_said_and_is_no_good_news(world: World) -> None:
    world.live_days(35, replace(FEW, requests=2))
    point = world.point()
    assert (point.state, point.size) == (PointState.NOT_ENOUGH_DATA, 56)
    assert point.reason == "Only 56 requests in the last 28 days. It takes 100."
    assert world.alerts() == []


def test_traffic_that_dries_up_is_said(scored: World) -> None:
    scored.live_days(35, replace(FEW, requests=1))
    assert scored.point(INPUTS).state is PointState.NOT_ENOUGH_DATA
    assert scored.point(QUALITY).state is PointState.NOT_ENOUGH_DATA


def test_without_any_request_there_is_no_point(world: World) -> None:
    world.live_days(3)
    now = world.service.traffic(CLAIMS_LINE_ID)
    assert (now.inputs, now.inputs_start) == (None, None)


# Expected changes, and a new start


def test_an_expected_change_makes_no_alert_until_its_day(started: World) -> None:
    days_until(started, AlertKind.INPUTS_CHANGED, APPEALS)
    until = started.clock.now + timedelta(days=10)
    started.service.live_traffic.expect(
        CLAIMS_LINE_ID, [InputKind.TASK], until, "The winter campaign", actor=LOCAL_USER
    )
    assert started.alerts() == []
    assert started.point().state is PointState.EXPECTED
    [mark] = started.service.traffic(CLAIMS_LINE_ID).expected
    assert (mark.reason, mark.until, mark.set_by) == ("The winter campaign", until, "Local user")
    started.live_days(9, APPEALS)
    assert started.alerts() == []
    assert all(it.is_expected for it in started.point().moves)
    started.live_days(2, APPEALS)
    assert started.alerts(AlertKind.INPUTS_CHANGED), "it goes on after its last day"


def test_another_change_during_a_campaign_is_still_found(started: World) -> None:
    until = started.clock.now + timedelta(days=60)
    started.service.live_traffic.expect(
        CLAIMS_LINE_ID, [InputKind.TASK], until, "The winter campaign", actor=LOCAL_USER
    )
    started.live_days(5, APPEALS)
    assert started.alerts() == []
    days_until(started, AlertKind.INPUTS_CHANGED, replace(APPEALS, tokens=1200.0))
    [alert] = started.alerts()
    assert [it.key for it in alert.findings] == ["inputs:length"]


def test_an_expected_change_can_end_early(started: World) -> None:
    traffic = started.service.live_traffic
    until = started.clock.now + timedelta(days=60)
    traffic.expect(CLAIMS_LINE_ID, [InputKind.TASK], until, "Winter", actor=LOCAL_USER)
    started.live_days(5, APPEALS)
    [mark] = started.service.traffic(CLAIMS_LINE_ID).expected
    traffic.end_expected(CLAIMS_LINE_ID, mark.id, actor=LOCAL_USER)
    assert started.service.traffic(CLAIMS_LINE_ID).expected == ()
    assert started.alerts(AlertKind.INPUTS_CHANGED)


@pytest.mark.parametrize(
    ("kinds", "days", "reason"),
    [
        ([], 5, "Winter"),
        ([InputKind.TASK], 5, "  "),
        ([InputKind.TASK], -1, "Winter"),
        ([InputKind.TASK], 400, "Winter"),
    ],
)
def test_what_cannot_be_expected(
    world: World, kinds: list[InputKind], days: int, reason: str
) -> None:
    until = world.clock.now + timedelta(days=days)
    with pytest.raises(LiveSampleNotValidError):
        world.service.live_traffic.expect(CLAIMS_LINE_ID, kinds, until, reason, actor=LOCAL_USER)


def test_a_change_that_stays_becomes_the_new_start(started: World) -> None:
    days_until(started, AlertKind.INPUTS_CHANGED, APPEALS)
    started.service.live_traffic.start_anew(
        CLAIMS_LINE_ID, INPUTS, "Appeals belong to it now", actor=LOCAL_USER
    )
    assert started.alerts() == []
    assert started.point().state is PointState.STARTING
    started.live_days(8, APPEALS)
    assert started.point().state is PointState.NO_CLEAR_CHANGE
    start = started.service.traffic(CLAIMS_LINE_ID).inputs_start
    assert start is not None and start.reason == "Appeals belong to it now"
    started.live_days(9, NORMAL)
    assert started.alerts(AlertKind.INPUTS_CHANGED), "the old mix is a change now"


def test_the_quality_can_start_anew_too(scored: World) -> None:
    days_until(scored, AlertKind.QUALITY_FELL, WORSE)
    scored.service.live_traffic.start_anew(
        CLAIMS_LINE_ID, QUALITY, "The questions are harder now", actor=LOCAL_USER
    )
    scored.live_days(8, WORSE)
    assert scored.alerts() == []
    assert scored.point(QUALITY).state is PointState.NO_CLEAR_CHANGE


# The reference, the judge and the versions


def causes(world: World) -> list[object]:
    """Why each comparison of the quality began, as the timeline of a model line reads it."""
    return [
        it.details["cause"]
        for it in world.security.audit.entries
        if it.action == "monitoring.comparison_started" and it.details["kind"] == QUALITY.value
    ]


@pytest.mark.parametrize("what", ["reference", "judge"])
def test_another_reference_or_judge_starts_the_comparison_anew(scored: World, what: str) -> None:
    """A stricter one would look like a worse model."""
    scored.live_days(3, NORMAL)
    setattr(scored.judge, what, (f"{what}-2", "Sample: B"))
    scored.live_days(1, WORSE)
    point = scored.point(QUALITY)
    assert (point.state, point.size) == (PointState.STARTING, 40)
    start = scored.service.traffic(CLAIMS_LINE_ID).quality_start
    assert start is not None and start.until is None
    assert start.reason.startswith(f"The {what} changed from Sample: ")
    assert causes(scored) == ["first", what]
    scored.live_days(8, WORSE)
    assert scored.point(QUALITY).state is PointState.NO_CLEAR_CHANGE
    assert scored.alerts() == []


def test_a_new_version_is_compared_with_the_start_of_the_one_before(scored: World) -> None:
    scored.go_back()
    scored.street.version_id = ROLLBACK_VERSION_ID
    days_until(scored, AlertKind.QUALITY_FELL, WORSE)
    [alert] = scored.alerts(AlertKind.QUALITY_FELL)
    assert alert.version_id == ROLLBACK_VERSION_ID
    assert "(v3)" in alert.detail


def test_a_better_version_is_measured_by_what_it_can_do(scored: World) -> None:
    scored.go_back()
    scored.street.version_id = ROLLBACK_VERSION_ID
    better = replace(NORMAL, good=0.97)
    scored.live_days(8, better)
    start = scored.service.traffic(CLAIMS_LINE_ID).quality_start
    assert start is not None and "is clearly better than v3" in start.reason
    assert start.rate is not None and start.rate > 0.93
    assert causes(scored) == ["first", "better"]
    # As good as the version before, and still worse than it was.
    days_until(scored, AlertKind.QUALITY_FELL, replace(NORMAL, good=0.80))


# Consent, redaction and retention


def test_only_what_may_be_stored_is_drawn(world: World) -> None:
    world.score_live_answers()
    world.live_days(8, replace(NORMAL, stored=0.1))
    assert world.judge.read
    assert set(world.judge.read) <= set(world.stored.kept)
    assert world.point(QUALITY).size < world.point(INPUTS).size / 5


def test_an_answer_whose_consent_was_withdrawn_is_not_read(world: World) -> None:
    world.score_live_answers()
    world.judge.problem = "Sample: nobody checked the judge."
    world.live_days(1, NORMAL)
    waiting = world.service.traffic(CLAIMS_LINE_ID).waiting
    assert waiting == 40
    for trace_id in list(world.stored.kept):
        world.stored.withdraw(trace_id)
    world.judge.problem = None
    world.clock.go(hours=2)
    world.look()
    assert world.judge.read == []
    assert world.service.traffic(CLAIMS_LINE_ID).waiting == 0


def test_answers_that_a_judge_cannot_read_are_not_drawn(world: World) -> None:
    world.score_live_answers()
    today = world.clock.now.replace(hour=0)
    world.street.day(today, NORMAL)
    for trace_id, trace in list(world.stored.kept.items())[:150]:
        world.stored.kept[trace_id] = replace(trace, can_be_scored=False)
    world.live_days(1)
    assert 0 < len(world.judge.read) <= 50


def test_no_text_of_a_user_is_in_a_table_an_alert_or_the_log(scored: World) -> None:
    storm = replace(NORMAL, topics={"storm": 1.0})
    days_until(scored, AlertKind.INPUTS_CHANGED, storm)
    with scored.database.read_session() as session:
        names = session.scalars(text("SELECT name FROM sqlite_master WHERE type = 'table'")).all()
        rows = [
            str(tuple(row))
            for name in names
            for row in session.execute(text(f"SELECT * FROM {name}"))
        ]
    everything = "\n".join([*rows, *(str(it) for it in scored.security.audit.entries)])
    for part in ("tiles off", "Which claim", "Aadorf", "Sample: it is claim"):
        assert part not in everything


# Shares, days and money


def test_a_share_for_one_task(world: World) -> None:
    settings = LiveSampleSettings(is_on=True, rate=0.0, task_rates={"claims-status": 0.5})
    world.score_live_answers(settings=settings)
    world.live_days(2, NORMAL)
    assert world.judge.read
    assert {world.stored.kept[it].task for it in world.judge.read} == {"claims-status"}


def test_the_sample_is_off_until_somebody_turns_it_on(world: World) -> None:
    world.live_days(9, NORMAL)
    assert world.judge.read == []
    now = world.service.traffic(CLAIMS_LINE_ID)
    assert (now.quality, now.sample.is_on) == ((), False)
    assert now.inputs is not None and now.inputs.state is PointState.NO_CLEAR_CHANGE
    world.score_live_answers()
    world.look()
    assert len(world.judge.read) == 40, "yesterday is scored at once"


def test_it_needs_a_budget(world: World) -> None:
    with pytest.raises(LiveSampleNotValidError, match="No budget"):
        world.score_live_answers(budget=None)
    with pytest.raises(LiveSampleNotValidError, match="more than zero"):
        world.score_live_answers(budget="0")
    world.score_live_answers(budget="5")
    world.score_live_answers(budget=None)  # the one that is set stays


def test_a_used_up_budget_stops_the_scoring_and_says_so(world: World) -> None:
    world.judge.price = CENT
    world.score_live_answers(budget="1.00")
    world.live_days(3, NORMAL)
    assert len(world.judge.read) == 100
    now = world.service.traffic(CLAIMS_LINE_ID)
    assert now.spent == now.budget
    assert now.waiting == 20
    [alert] = world.alerts(AlertKind.QUALITY_NOT_SCORED)
    assert "Nobody knows whether they got worse." in alert.detail
    assert world.point(QUALITY).state is PointState.NOT_RUN
    assert world.point(INPUTS).size > 0, "what people ask costs nothing, and goes on"
    world.score_live_answers(budget="10.00")
    world.look()
    assert len(world.judge.read) == 120
    assert world.alerts() == []
    assert world.point(QUALITY).state is PointState.STARTING


def test_a_new_month_goes_on_by_itself(world: World) -> None:
    world.clock.now = datetime(2026, 12, 29, 12, tzinfo=UTC)
    world.judge.price = CENT
    world.score_live_answers(budget="0.50")
    world.live_days(3, NORMAL)  # the third look is on 1 January
    assert len(world.judge.read) == 100
    assert world.service.traffic(CLAIMS_LINE_ID).waiting == 20


def test_answers_that_waited_too_long_are_left_out(world: World) -> None:
    world.score_live_answers()
    world.judge.problem = "Sample: nobody checked the judge."
    world.live_days(10, NORMAL)
    [alert] = world.alerts()
    assert (alert.kind, alert.count) == (AlertKind.QUALITY_NOT_SCORED, 10)
    assert alert.next_step == "Compare the judge with people."
    assert world.service.traffic(CLAIMS_LINE_ID).waiting == 7 * 40
    world.judge.problem = None
    world.live_days(1, NORMAL)
    assert len(world.judge.read) == 7 * 40
    assert (world.point(QUALITY).state, world.alerts()) == (PointState.STARTING, [])


def test_a_judge_that_gives_no_result_is_no_good_news(scored: World) -> None:
    for _ in range(3):
        today = scored.clock.now.replace(hour=0)
        scored.street.day(today, NORMAL)
        scored.judge.no_result |= set(scored.stored.kept)
        scored.live_days(1)
    point = scored.point(QUALITY)
    assert (point.state, point.not_scored) == (PointState.NOT_RUN, 120)
    assert scored.alerts(AlertKind.QUALITY_NOT_SCORED)


# When something is broken


def test_a_log_that_cannot_be_read_gives_an_alert_and_is_read_later(started: World) -> None:
    started.router.broken = RuntimeError("made up")
    started.live_days(2, NORMAL)
    [alert] = started.alerts(AlertKind.INPUTS_NOT_READ)
    assert alert.count == 2
    assert "Nobody knows whether people ask something else now." in alert.detail
    started.clock.go(hours=2)
    started.router.broken = None
    started.look()
    assert started.alerts() == []
    assert started.point(INPUTS).until == started.clock.now.replace(hour=0)
    assert len(started.service.points(CLAIMS_LINE_ID, INPUTS)) == 9, "no day is missing"


def test_stored_requests_that_cannot_be_read_do_not_stop_the_rest(world: World) -> None:
    world.stored.broken = RuntimeError("made up")
    world.live_days(8, NORMAL)
    now = world.service.traffic(CLAIMS_LINE_ID)
    assert now.inputs is not None
    assert (now.inputs.state, now.inputs.questions) == (PointState.NO_CLEAR_CHANGE, 0)
    assert now.words_problem == "The stored questions could not be read at the last time."


def test_no_answer_is_drawn_or_paid_for_twice_after_a_crash(world: World) -> None:
    world.score_live_answers()
    world.judge.broken = RuntimeError("made up")
    world.live_days(1, NORMAL)
    world.judge.broken = None
    world.new_service()
    world.look()
    world.look()
    assert len(world.judge.read) == len(set(world.judge.read)) == 40


def test_the_days_while_the_app_was_closed_are_caught_up(started: World) -> None:
    for _ in range(5):
        started.street.day(started.clock.now.replace(hour=0), APPEALS)
        started.clock.go(days=1)
    started.new_service()
    started.look()
    assert len(started.service.points(CLAIMS_LINE_ID, INPUTS)) == 12
    [alert] = started.alerts(AlertKind.INPUTS_CHANGED)
    assert alert.count == 1


def test_closing_the_app_stops_after_the_answer_that_is_scored(world: World) -> None:
    world.score_live_answers()
    world.street.day(world.clock.now.replace(hour=0), NORMAL)
    world.clock.go(days=1)
    score = world.judge.score_live_answer

    def score_and_close(*args: object, **more: object) -> object:
        assert more["cancel"] is not None  # So that a slow answer ends at once.
        world.service.live_traffic.close()
        return score(*args, **more)  # type: ignore[arg-type]

    world.judge.score_live_answer = score_and_close  # type: ignore[method-assign,assignment]
    world.look()
    assert len(world.judge.read) == 1
    assert world.alerts() == []


# Lines, versions and settings


def test_a_line_without_a_live_version_is_left_alone(started: World) -> None:
    days_until(started, AlertKind.INPUTS_CHANGED, APPEALS)
    live = started.registry.versions[LIVE_VERSION_ID]
    started.registry.versions[LIVE_VERSION_ID] = replace(live, status=VersionStatus.RETIRED)
    started.look()
    assert started.alerts() == []


def test_turning_it_off_forgets_what_waits(world: World) -> None:
    world.score_live_answers()
    world.judge.problem = "Sample: nobody checked the judge."
    world.live_days(1, NORMAL)
    assert world.alerts(AlertKind.QUALITY_NOT_SCORED)
    world.score_live_answers(settings=LiveSampleSettings(is_on=False))
    assert world.alerts() == []
    assert world.service.traffic(CLAIMS_LINE_ID).waiting == 0


@pytest.mark.parametrize(
    "settings",
    [
        LiveSampleSettings(is_on=True, rate=0.0),
        LiveSampleSettings(is_on=True, rate=1.5),
        LiveSampleSettings(is_on=True, task_rates={"a": -0.1}),
        LiveSampleSettings(is_on=True, most_a_day=0),
        LiveSampleSettings(is_on=True, most_a_day=5000),
    ],
)
def test_settings_that_make_no_sense(world: World, settings: LiveSampleSettings) -> None:
    with pytest.raises(LiveSampleNotValidError):
        world.score_live_answers(settings=settings)


def test_it_is_not_turned_on_when_it_could_not_work(world: World) -> None:
    world.judge.problem = "Sample: nobody checked the judge."
    with pytest.raises(LiveSampleNotValidError, match="nobody checked the judge"):
        world.score_live_answers()
    world.judge.problem = None
    world.stored.why_none = "Sample: no request is stored."
    with pytest.raises(LiveSampleNotValidError, match="no request is stored"):
        world.score_live_answers()


def test_an_archived_line_cannot_be_changed(world: World) -> None:
    traffic = world.service.live_traffic
    with pytest.raises(LineArchivedError):
        traffic.start_anew(ARCHIVED_LINE_ID, INPUTS, "Because", actor=LOCAL_USER)


def test_what_people_decide_is_in_the_activity_log(scored: World) -> None:
    traffic = scored.service.live_traffic
    until = scored.clock.now + timedelta(days=5)
    traffic.expect(CLAIMS_LINE_ID, [InputKind.WORDS], until, "Winter", actor=LOCAL_USER)
    traffic.start_anew(CLAIMS_LINE_ID, QUALITY, "Another rule", actor=LOCAL_USER)
    log = {it.action: it for it in scored.security.audit.entries}
    assert log["monitoring.live_sample_changed"].details["budget"] == "100.00 USD"
    assert log["monitoring.change_expected"].details["reason"] == "Winter"
    assert log["monitoring.comparison_restarted"].actor == LOCAL_USER
    assert causes(scored) == ["first", "by_hand"]


def test_deleting_a_line_deletes_its_live_traffic(scored: World) -> None:
    held = scored.service.count_for(CLAIMS_LINE_ID)
    assert held["days of live traffic"] > 7
    assert held["scored live answers"] == 280
    scored.service.delete_line(CLAIMS_LINE_ID)
    assert sum(scored.service.count_for(CLAIMS_LINE_ID).values()) == 0
    assert scored.service.points(CLAIMS_LINE_ID, INPUTS) == []

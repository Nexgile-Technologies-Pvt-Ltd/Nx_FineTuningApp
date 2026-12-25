"""The real module and its stand-in keep the same promises."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from nx_engine.contracts.monitoring import (
    CheckState,
    DocumentEffect,
    HealthState,
    LineNotWatchedError,
    Monitoring,
    NothingToCheckError,
    PointState,
    RefreshNotPossibleError,
    RefreshTrigger,
    TrafficKind,
    WatchState,
)
from nx_engine.core.ids import new_id
from nx_engine.fakes.monitoring import FakeMonitoring
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID

from .crowd import Crowd
from .road import Road
from .support import GOOD, World


def _real(tmp_path: Path) -> Monitoring:
    world = World(tmp_path / "test.db")
    world.score_live_answers()
    world.live_days(8, Crowd())
    world.tick()
    world.check(*GOOD)
    Road(world).drive(11)
    world.library.change(3, p4="The limit is 40 days now.")
    world.library.cut()
    world.library.add_rows(3, 4)
    world.service.refreshes.tick()
    world.tick()
    return world.service


def _fake(tmp_path: Path) -> Monitoring:
    return FakeMonitoring()


@pytest.fixture(params=[_real, _fake], ids=["real", "fake"])
def monitoring(request: pytest.FixtureRequest, tmp_path: Path) -> Monitoring:
    make: Callable[[Path], Monitoring] = request.param
    return make(tmp_path)


def test_it_is_the_contract(monitoring: Monitoring) -> None:
    assert isinstance(monitoring, Monitoring)


def test_a_line_that_was_checked_is_fine_and_shows_its_next_check(monitoring: Monitoring) -> None:
    watch = monitoring.watch(CLAIMS_LINE_ID)
    assert watch.state is WatchState.FINE
    assert watch.next_check_at is not None
    assert watch.last is not None and watch.last.state is CheckState.FINE
    assert monitoring.checks(CLAIMS_LINE_ID)[0] == watch.last
    assert list(monitoring.alerts(line_id=CLAIMS_LINE_ID)) == []


def test_a_line_without_a_live_version(monitoring: Monitoring) -> None:
    watch = monitoring.watch(FRAUD_LINE_ID)
    assert (watch.state, watch.next_check_at) == (WatchState.NO_LIVE_VERSION, None)
    with pytest.raises(NothingToCheckError):
        monitoring.check_now(FRAUD_LINE_ID)


def test_an_unknown_line(monitoring: Monitoring) -> None:
    with pytest.raises(LineNotWatchedError):
        monitoring.watch(new_id())


def test_a_check_now_waits_and_is_not_added_twice(monitoring: Monitoring) -> None:
    [first] = monitoring.check_now(CLAIMS_LINE_ID)
    [second] = monitoring.check_now(CLAIMS_LINE_ID)
    assert first.id == second.id
    assert (first.state, first.by_hand) == (CheckState.WAITING, True)
    running = monitoring.watch(CLAIMS_LINE_ID).running
    assert running is not None and running.id == first.id


def test_what_the_live_traffic_says(monitoring: Monitoring) -> None:
    now = monitoring.traffic(CLAIMS_LINE_ID)
    assert now.inputs is not None and now.inputs.state is PointState.NO_CLEAR_CHANGE
    assert now.inputs.size > 0
    [quality] = now.quality
    assert quality.version_name == "v3"
    assert quality.good <= quality.size
    assert now.budget is not None and now.spent is not None and now.spent < now.budget
    assert monitoring.points(CLAIMS_LINE_ID, TrafficKind.INPUTS)[0] == now.inputs
    assert monitoring.points(CLAIMS_LINE_ID, TrafficKind.QUALITY)[0] == quality
    some = monitoring.points(CLAIMS_LINE_ID, TrafficKind.QUALITY, version_id=new_id())
    assert list(some) == []


def test_a_line_without_live_traffic(monitoring: Monitoring) -> None:
    now = monitoring.traffic(FRAUD_LINE_ID)
    assert (now.inputs, now.quality, now.waiting) == (None, (), 0)
    assert not now.sample.is_on
    assert now.scoring_problem
    with pytest.raises(LineNotWatchedError):
        monitoring.traffic(new_id())
    with pytest.raises(LineNotWatchedError):
        monitoring.points(new_id(), TrafficKind.INPUTS)


def test_whether_the_live_versions_fail(monitoring: Monitoring) -> None:
    now = monitoring.step_back(CLAIMS_LINE_ID)
    [health] = now.versions
    assert (health.version_name, health.state) == ("v3", HealthState.WORKS)
    assert 0 <= health.failed < health.requests
    assert health.p95_seconds is not None
    assert now.rules.is_on and now.looked_at is not None
    assert (now.problem, now.open, now.earlier) == (None, None, ())
    assert monitoring.step_back(FRAUD_LINE_ID).versions == ()
    with pytest.raises(LineNotWatchedError):
        monitoring.step_back(new_id())


def test_a_refresh_starts_from_what_changed(monitoring: Monitoring) -> None:
    plan = monitoring.plan_refresh(CLAIMS_LINE_ID)
    assert (plan.version_name, plan.problem) == ("v3", None)
    assert [it.effect for it in plan.documents] == [DocumentEffect.CHANGED]
    assert (plan.rows_out, plan.rows_new, plan.goes_on) == (1, 1, True)
    assert plan.rows_kept < plan.rows_total
    before = monitoring.refresh(CLAIMS_LINE_ID)
    assert (before.current, before.last, before.changed_count) == (None, None, 1)
    assert not before.rules.is_automatic and not before.rules.goes_live_alone
    started = monitoring.start_refresh(CLAIMS_LINE_ID, reason="The new guide is out.")
    assert (started.trigger, started.from_version_name) == (RefreshTrigger.PERSON, "v3")
    current = monitoring.refresh(CLAIMS_LINE_ID).current
    assert current is not None and current.id == started.id
    assert not current.state.has_ended
    with pytest.raises(RefreshNotPossibleError):
        monitoring.start_refresh(CLAIMS_LINE_ID)


def test_a_new_start_uses_all_rows_that_hold(monitoring: Monitoring) -> None:
    plan = monitoring.plan_refresh(CLAIMS_LINE_ID, from_the_start=True)
    assert not plan.goes_on
    assert plan.rows_kept == plan.rows_total - plan.rows_out


def test_nothing_to_refresh_without_a_live_version(monitoring: Monitoring) -> None:
    assert monitoring.plan_refresh(FRAUD_LINE_ID).problem == "No version is live."
    with pytest.raises(RefreshNotPossibleError):
        monitoring.start_refresh(FRAUD_LINE_ID)
    for call in (monitoring.refresh, monitoring.plan_refresh, monitoring.start_refresh):
        with pytest.raises(LineNotWatchedError):
            call(new_id())

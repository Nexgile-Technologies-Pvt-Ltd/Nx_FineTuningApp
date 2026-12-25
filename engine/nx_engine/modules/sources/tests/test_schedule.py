"""When a sync starts by itself, with a clock that the test moves."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nx_engine.modules.sources.schedule import Every, Schedule, ScheduleError, Ticker
from nx_engine.modules.sources.service import NotAllowedHereError
from nx_engine.modules.sources.tests.standins import World

HOUR = timedelta(hours=1)


@pytest.fixture
def berlin(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    if not hasattr(time, "tzset"):
        pytest.skip("this system has no way to change the time zone for one program")
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def world() -> World:
    return World()


def connect(world: World, folder: Path, schedule: Schedule | None = None) -> str:
    source = world.service.create_source(
        "project-1", "Folder", "local_folder", {"folder": str(folder)}
    )
    if schedule is not None:
        world.service.update_source(source.id, schedule=schedule)
    return source.id


def triggers(world: World, source_id: str) -> list[str]:
    return [sync.trigger for sync in world.service.list_syncs(source_id).items]


def test_times_are_those_of_the_clock_on_the_wall(berlin: None) -> None:
    daily = Schedule(Every.DAY, "02:30")
    winter = datetime(2026, 3, 27, 12, 0, tzinfo=UTC)
    first = daily.next_after(winter)
    assert first == datetime(2026, 3, 28, 1, 30, tzinfo=UTC)
    # On 29 March 2026 the clocks go from 02:00 to 03:00, so 02:30 does not exist that day.
    second = daily.next_after(first)
    assert second is not None
    assert second.date() == datetime(2026, 3, 29, tzinfo=UTC).date()
    third = daily.next_after(second)
    assert third == datetime(2026, 3, 30, 0, 30, tzinfo=UTC), "02:30 in summer"


def test_a_time_that_comes_twice_is_used_once(berlin: None) -> None:
    # On 25 October 2026 the clocks go back from 03:00 to 02:00.
    daily = Schedule(Every.DAY, "02:30")
    first = daily.next_after(datetime(2026, 10, 24, 12, 0, tzinfo=UTC))
    assert first == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert daily.next_after(first) == datetime(2026, 10, 26, 1, 30, tzinfo=UTC)


def test_every_week_on_one_day(berlin: None) -> None:
    weekly = Schedule(Every.WEEK, "09:00", weekday=2)
    monday = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    first = weekly.next_after(monday)
    assert first == datetime(2026, 3, 4, 8, 0, tzinfo=UTC)
    assert weekly.next_after(first) == datetime(2026, 3, 11, 8, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("every", "hours"), [(Every.HOUR, 1), (Every.SIX_HOURS, 6), (Every.NEVER, None)]
)
def test_simple_distances(every: Every, hours: int | None) -> None:
    now = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    expected = now + timedelta(hours=hours) if hours is not None else None
    assert Schedule(every).next_after(now) == expected


@pytest.mark.parametrize(("at", "weekday"), [("24:00", 0), ("noon", 0), ("", 0), ("09:00", 7)])
def test_times_that_do_not_exist_are_refused(at: str, weekday: int) -> None:
    with pytest.raises(ScheduleError):
        Schedule(Every.WEEK, at, weekday)


def test_a_sync_starts_when_its_time_has_come(world: World, tmp_path: Path) -> None:
    source_id = connect(world, tmp_path, Schedule(Every.HOUR))
    world.service.start_sync(source_id)
    world.work()
    assert world.service.start_due_syncs() == []
    world.clock.time += HOUR
    assert len(world.service.start_due_syncs()) == 1
    assert world.service.start_due_syncs() == [], "the next one is an hour away"
    world.work()
    assert triggers(world, source_id) == ["schedule", "manual"]


def test_times_that_were_missed_count_once(world: World, tmp_path: Path) -> None:
    source_id = connect(world, tmp_path, Schedule(Every.HOUR))
    world.service.start_sync(source_id)
    world.work()
    world.clock.time += timedelta(days=9)  # The computer was off.
    assert len(world.service.start_due_syncs()) == 1
    world.work()
    assert world.service.start_due_syncs() == []
    following = world.service.get_source(source_id).next_sync_at
    assert following is not None
    assert timedelta() < following - world.clock.time <= HOUR


def test_the_next_sync_waits_for_the_one_that_runs(world: World, tmp_path: Path) -> None:
    source_id = connect(world, tmp_path, Schedule(Every.HOUR))
    world.service.start_sync(source_id)
    for _ in range(4):
        world.clock.time += HOUR
        assert world.service.start_due_syncs() == []
    world.work()
    assert len(world.service.start_due_syncs()) == 1, "it starts after the end, and only once"
    world.work()
    assert triggers(world, source_id) == ["schedule", "manual"]
    assert world.service.start_due_syncs() == []


def test_the_first_sync_is_never_started_by_the_schedule(world: World, tmp_path: Path) -> None:
    source_id = connect(world, tmp_path, Schedule(Every.HOUR))
    world.clock.time += 5 * HOUR
    assert world.service.start_due_syncs() == []
    assert triggers(world, source_id) == []


def test_a_clock_that_was_years_ahead_does_not_stop_the_schedule(
    world: World, tmp_path: Path
) -> None:
    right = world.clock.time
    world.clock.time = right + timedelta(days=2000)
    source_id = connect(world, tmp_path, Schedule(Every.DAY))
    world.service.start_sync(source_id)
    world.work()
    world.clock.time = right
    assert world.service.start_due_syncs() == []
    world.clock.time += timedelta(days=1, minutes=1)
    assert len(world.service.start_due_syncs()) == 1


def test_a_source_without_schedule_or_that_was_removed_stays_quiet(
    world: World, tmp_path: Path
) -> None:
    source_id = connect(world, tmp_path, Schedule(Every.HOUR))
    world.service.start_sync(source_id)
    world.work()
    world.service.update_source(source_id, schedule=Schedule())
    world.clock.time += 2 * HOUR
    assert world.service.start_due_syncs() == []
    world.service.update_source(source_id, schedule=Schedule(Every.HOUR))
    world.service.remove_source(source_id)
    world.clock.time += 2 * HOUR
    assert world.service.start_due_syncs() == []


def test_uploads_have_no_schedule(world: World) -> None:
    source_id, _ = world.service.start_uploads("project-1")
    with pytest.raises(NotAllowedHereError):
        world.service.update_source(source_id, schedule=Schedule(Every.HOUR))


def test_the_ticker_goes_on_after_an_error() -> None:
    enough = threading.Event()
    calls = []

    def tick() -> None:
        calls.append(1)
        if len(calls) == 3:
            enough.set()
        raise OSError("made up")

    ticker = Ticker(tick, seconds=0.001)
    ticker.start()
    assert enough.wait(5)
    ticker.close()
    count = len(calls)
    time.sleep(0.02)
    assert len(calls) == count, "nothing starts after the workspace is closed"

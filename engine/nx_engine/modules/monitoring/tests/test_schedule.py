"""The next moment of a schedule. Pure calculation, with a made-up clock and time zone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nx_engine.contracts.monitoring import CheckEvery, ScheduleNotValidError, WatchSchedule
from nx_engine.modules.monitoring.schedule import Ticker, check_schedule, next_after

BERLIN = ZoneInfo("Europe/Berlin")


def in_berlin(moment: datetime) -> datetime:
    """What ``datetime.astimezone()`` does on a computer in Berlin."""
    return moment.replace(tzinfo=BERLIN) if moment.tzinfo is None else moment.astimezone(BERLIN)


def berlin(*when: int) -> datetime:
    return datetime(*when, tzinfo=BERLIN)  # type: ignore[misc,arg-type]


@pytest.mark.parametrize(
    ("schedule", "now", "expected"),
    [
        (WatchSchedule(), berlin(2026, 12, 1, 1, 59), berlin(2026, 12, 1, 2, 0)),
        (WatchSchedule(), berlin(2026, 12, 1, 2, 0), berlin(2026, 12, 2, 2, 0)),
        (WatchSchedule(at="23:30"), berlin(2026, 12, 31, 23, 45), berlin(2027, 1, 1, 23, 30)),
        (
            WatchSchedule(every=CheckEvery.HOUR),
            berlin(2026, 12, 1, 9, 20),
            berlin(2026, 12, 1, 10, 0),
        ),
        (
            WatchSchedule(every=CheckEvery.SIX_HOURS),
            berlin(2026, 12, 1, 18, 0),
            berlin(2026, 12, 2, 0, 0),
        ),
        # 1 December 2026 is a Tuesday.
        (
            WatchSchedule(every=CheckEvery.WEEK, weekday=1, at="08:00"),
            berlin(2026, 12, 1, 7, 0),
            berlin(2026, 12, 1, 8, 0),
        ),
        (
            WatchSchedule(every=CheckEvery.WEEK, weekday=1, at="08:00"),
            berlin(2026, 12, 1, 8, 0),
            berlin(2026, 12, 8, 8, 0),
        ),
    ],
)
def test_the_next_moment(schedule: WatchSchedule, now: datetime, expected: datetime) -> None:
    assert next_after(schedule, now.astimezone(UTC), in_berlin) == expected.astimezone(UTC)


def test_two_o_clock_stays_two_o_clock_when_the_time_changes() -> None:
    """In Berlin, summer time ended on 25 October 2026, so that day had 25 hours."""
    schedule = WatchSchedule(at="04:00")
    first = next_after(schedule, berlin(2026, 10, 24, 3, 0).astimezone(UTC), in_berlin)
    second = next_after(schedule, first, in_berlin)
    assert [in_berlin(it).hour for it in (first, second)] == [4, 4]
    assert second - first == timedelta(hours=25)


def test_a_time_that_a_day_does_not_have_still_gives_one_check() -> None:
    """On 28 March 2027 the clocks in Berlin go from 02:00 to 03:00, so there is no 02:30."""
    schedule = WatchSchedule(at="02:30")
    found = next_after(schedule, berlin(2027, 3, 27, 12, 0).astimezone(UTC), in_berlin)
    assert in_berlin(found).date().isoformat() == "2027-03-28"
    assert in_berlin(next_after(schedule, found, in_berlin)).date().isoformat() == "2027-03-29"


@pytest.mark.parametrize("at", ["01:30", "02:00", "02:30", "03:00"])
def test_every_day_of_a_year_has_exactly_one_check(at: str) -> None:
    now = berlin(2026, 12, 31, 12, 0).astimezone(UTC)
    days = []
    for _ in range(365):
        now = next_after(WatchSchedule(at=at), now, in_berlin)
        days.append(in_berlin(now).date())
    assert len(set(days)) == 365
    assert days[-1].isoformat() == "2027-12-31"


@pytest.mark.parametrize(
    ("schedule", "says"),
    [
        (WatchSchedule(at="25:00"), "does not exist"),
        (WatchSchedule(at="soon"), "does not exist"),
        (WatchSchedule(every=CheckEvery.WEEK, weekday=7), "does not exist"),
        (WatchSchedule(time_limit_minutes=1), "5 minutes to 48 hours"),
        (WatchSchedule(time_limit_minutes=48 * 60 + 1), "5 minutes to 48 hours"),
        (WatchSchedule(is_on=False), "needs a reason"),
        (WatchSchedule(is_on=False, off_reason="  "), "needs a reason"),
    ],
)
def test_a_schedule_that_makes_no_sense_is_refused(schedule: WatchSchedule, says: str) -> None:
    with pytest.raises(ScheduleNotValidError, match=says) as caught:
        check_schedule(schedule)
    assert caught.value.next_step


def test_the_clockwork_goes_on_after_an_error() -> None:
    import threading

    done, calls = threading.Event(), []

    def tick() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("one bad moment")
        done.set()

    ticker = Ticker(tick, 0.01)
    ticker.start()
    try:
        assert done.wait(10)
    finally:
        ticker.close()


def test_the_clockwork_can_be_woken() -> None:
    import threading

    calls = threading.Semaphore(0)
    ticker = Ticker(calls.release, 3600)
    ticker.start()
    try:
        assert calls.acquire(timeout=10)
        ticker.wake()
        assert calls.acquire(timeout=10)
    finally:
        ticker.close()

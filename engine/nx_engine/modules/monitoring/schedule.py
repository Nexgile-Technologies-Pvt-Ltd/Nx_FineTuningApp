"""The moments at which a model line is checked.

Only the next moment is kept. When the computer was off, it has passed, one check runs at the
next start, and the ones that were missed in between are not repeated.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta

from nx_engine.contracts.monitoring import CheckEvery, ScheduleNotValidError, WatchSchedule

_log = logging.getLogger(__name__)

SHORTEST_LIMIT, LONGEST_LIMIT = 5, 48 * 60
"""Minutes that a check may take at the least and at the most (proposed)."""

type WallClock = Callable[[datetime], datetime]
"""Gives a moment the time zone of this computer, with the rules of that very day."""


def this_computer(moment: datetime) -> datetime:
    return moment.astimezone()


def check_schedule(schedule: WatchSchedule) -> None:
    if _time(schedule.at) is None or not 0 <= schedule.weekday <= 6:
        raise ScheduleNotValidError(
            "This time or day does not exist.", next_step="Choose a time from 00:00 to 23:59."
        )
    if not SHORTEST_LIMIT <= schedule.time_limit_minutes <= LONGEST_LIMIT:
        raise ScheduleNotValidError(
            f"A check can take from {SHORTEST_LIMIT} minutes to {LONGEST_LIMIT // 60} hours.",
            next_step="Choose a time limit in between.",
        )
    if not schedule.is_on and not (schedule.off_reason or "").strip():
        raise ScheduleNotValidError(
            "Without checks nobody notices when the model gets worse, so this needs a reason.",
            next_step="Write why the checks are turned off.",
        )


def next_after(
    schedule: WatchSchedule, now: datetime, clock: WallClock = this_computer
) -> datetime:
    """The first moment of the schedule after ``now``, in UTC. 02:00 stays 02:00 when summer
    time begins or ends."""
    local = clock(now)
    if schedule.every is CheckEvery.HOUR:
        return (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    if schedule.every is CheckEvery.SIX_HOURS:
        times = [time(hour) for hour in (0, 6, 12, 18)]
    else:
        times = [_time(schedule.at) or time()]
    for days in range(9):
        day = local.date() + timedelta(days=days)
        if schedule.every is CheckEvery.WEEK and day.weekday() != schedule.weekday:
            continue
        for at in times:
            # A time without a zone takes the rules that hold on this computer on that day.
            moment = clock(datetime.combine(day, at)).astimezone(UTC)
            if moment > now:
                return moment
    raise AssertionError("a week has only seven days")


def _time(text: str) -> time | None:
    try:
        return datetime.strptime(text, "%H:%M").time()  # noqa: DTZ007
    except ValueError:
        return None


class Ticker:
    """Calls ``tick`` at once, and then again and again, in a thread of its own."""

    def __init__(self, tick: Callable[[], object], seconds: float) -> None:
        self._tick = tick
        self._seconds = seconds
        self._closed = False
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="monitoring", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        """Do not wait for the next turn."""
        self._wake.set()

    def close(self) -> None:
        self._closed = True
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(5.0)

    def _run(self) -> None:
        while not self._closed:
            try:
                self._tick()
            except Exception:
                # Checks that end because of one bad moment would go unnoticed for weeks.
                _log.exception("Monitoring could not look at the live versions")
            self._wake.wait(self._seconds)
            self._wake.clear()

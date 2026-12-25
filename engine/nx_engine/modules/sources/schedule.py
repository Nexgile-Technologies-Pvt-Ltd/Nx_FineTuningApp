"""When a source is synced by itself.

The times are those of the clock on this computer, so "every day at 02:00" stays at 02:00 when
summer time begins. Only the next time is kept. When the computer was off, that time has passed,
one sync runs at the next start, and the missed ones are not repeated.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from typing import Any, Self

from nx_engine.contracts.sources import SourcesError

log = logging.getLogger(__name__)

TICK_SECONDS = 30.0
CLOSE_SECONDS = 5.0


class Every(StrEnum):
    NEVER = "never"
    """Only when somebody presses "Sync now"."""
    HOUR = "hour"
    SIX_HOURS = "six_hours"
    DAY = "day"
    WEEK = "week"


class ScheduleError(SourcesError):
    code = "sources.schedule_not_valid"
    status = 422


@dataclass(frozen=True, slots=True)
class Schedule:
    every: Every = Every.NEVER
    at: str = "02:00"
    """For a day and a week, as hours and minutes."""
    weekday: int = 0
    """For a week. 0 is Monday."""

    def __post_init__(self) -> None:
        if _time(self.at) is None or not 0 <= self.weekday <= 6:
            raise ScheduleError(
                "This time or day does not exist.", "Choose a time from 00:00 to 23:59."
            )

    def next_after(self, now: datetime) -> datetime | None:
        if self.every is Every.NEVER:
            return None
        if self.every is Every.HOUR:
            return now + timedelta(hours=1)
        if self.every is Every.SIX_HOURS:
            return now + timedelta(hours=6)
        at = _time(self.at) or time()
        today = now.astimezone().date()
        for days in range(9):
            day = today + timedelta(days=days)
            if self.every is Every.WEEK and day.weekday() != self.weekday:
                continue
            # Without a time zone, Python takes the rules of this computer for that very day.
            moment = datetime.combine(day, at).astimezone(UTC)
            if moment > now:
                return moment
        raise AssertionError("a week has only seven days")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        if not data:
            return cls()
        return cls(Every(data["every"]), data["at"], data["weekday"])


class Ticker:
    """Calls ``tick`` at once and then again and again, in a thread of its own."""

    def __init__(self, tick: Callable[[], object], seconds: float = TICK_SECONDS) -> None:
        self._tick = tick
        self._seconds = seconds
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sources schedule", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        if self._thread.is_alive():
            self._thread.join(CLOSE_SECONDS)

    def _run(self) -> None:
        while True:
            try:
                self._tick()
            except Exception:
                # A schedule that ends because of one bad moment would go unnoticed for weeks.
                log.exception("The schedule of sources could not start a sync")
            if self._closed.wait(self._seconds):
                return


def _time(text: str) -> time | None:
    try:
        return datetime.strptime(text, "%H:%M").time()  # noqa: DTZ007
    except ValueError:
        return None

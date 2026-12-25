"""When a message goes out: together with others, not at night, or once a day."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from nx_engine.modules.projects.periods import read_zone

GATHER = timedelta(minutes=1)
"""So long the first one waits for others (proposed). A hundred failures at once are then one message."""
BETWEEN = timedelta(minutes=10)
"""At least so much time lies between two messages to the same address (proposed)."""
GIVE_UP_AFTER = timedelta(hours=24)
"""After this, a message is on the list of those that were not delivered (proposed)."""
LONGEST_WAIT = timedelta(hours=1)


@dataclass(frozen=True, slots=True, kw_only=True)
class When:
    time_zone: str
    quiet_from: time | None = None
    quiet_until: time | None = None
    summary_at: time | None = None
    """Once a day at this time. Then the quiet hours say nothing any more."""


def due(at: datetime, when: When) -> datetime:
    """When something that happened at `at` may go out."""
    ready = at + GATHER
    if when.summary_at is not None:
        return _next(ready, when.summary_at, when.time_zone)
    if when.quiet_from is None or when.quiet_until is None or when.quiet_from == when.quiet_until:
        return ready
    local = ready.astimezone(read_zone(when.time_zone)).time()
    first, last = when.quiet_from, when.quiet_until
    is_quiet = first <= local < last if first < last else local >= first or local < last
    return _next(ready, last, when.time_zone) if is_quiet else ready


def _next(moment: datetime, at: time, time_zone: str) -> datetime:
    """The next time that a clock in this zone shows `at`."""
    zone = read_zone(time_zone)
    day = moment.astimezone(zone).date()
    for number in range(3):
        found = datetime.combine(day + timedelta(days=number), at, tzinfo=zone).astimezone(UTC)
        if found >= moment:
            return found
    raise AssertionError("every clock shows each time once a day")


def wait_after(failures: int, asked: timedelta | None = None) -> timedelta:
    """How long to wait after so many failures in a row: 1, 2, 4 minutes and so on, at most an hour.

    `asked` is what the other side wants (`Retry-After`). It can only make the wait longer.
    """
    growing = timedelta(minutes=2 ** min(max(failures, 1) - 1, 10))
    return min(max(growing, asked or timedelta()), LONGEST_WAIT)

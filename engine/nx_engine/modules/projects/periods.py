"""Weeks, months and quarters as people mean them: in their own time zone.

Every border is the start of a day there, and a period includes its start and not its end. So an
hour belongs to exactly one day, also when a week crosses a month or the clock is changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from itertools import pairwise
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nx_engine.core.errors import InvalidError

_ONE_DAY = timedelta(days=1)
_ONE_WEEK = timedelta(days=7)
_LAST_YEAR = 9_000
"""Far enough from the end of what `date` can hold."""


class PeriodKind(StrEnum):
    WEEK = "week"  # starts on Monday
    MONTH = "month"
    QUARTER = "quarter"


class PeriodError(InvalidError):
    title = "This period cannot be shown"
    code = "projects.period_not_valid"


def read_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as error:
        raise PeriodError(
            f"“{name}” is not a time zone.", next_step="Use a name such as Europe/Berlin or UTC."
        ) from error


@dataclass(frozen=True, slots=True)
class Days:
    """Some days in a row in one time zone, from the first to the one after the last."""

    first: date
    after: date
    zone: ZoneInfo

    @property
    def last(self) -> date:
        return self.after - _ONE_DAY

    @property
    def start(self) -> datetime:
        return self._midnight(self.first)

    @property
    def end(self) -> datetime:
        """Not included."""
        return self._midnight(self.after)

    def _midnight(self, day: date) -> datetime:
        """The moment when the day begins. Where the clock jumps over midnight, it is the jump."""
        return datetime.combine(day, time.min, tzinfo=self.zone).astimezone(UTC)


@dataclass(frozen=True, slots=True)
class Period:
    kind: PeriodKind
    days: Days

    @classmethod
    def of(cls, kind: PeriodKind, day: date, zone: ZoneInfo) -> Period:
        """The week, month or quarter with this day in it."""
        if not 1970 <= day.year <= _LAST_YEAR:
            raise PeriodError("There is no data for this year.", next_step="Choose another date.")
        if kind is PeriodKind.WEEK:
            first = day - timedelta(days=day.weekday())
            return cls(kind, Days(first, first + _ONE_WEEK, zone))
        months = 1 if kind is PeriodKind.MONTH else 3
        first = date(day.year, (day.month - 1) // months * months + 1, 1)
        # 31 days after the start of a last month is always in the next month
        after = (first + timedelta(days=31 * months)).replace(day=1)
        return cls(kind, Days(first, after, zone))

    @property
    def before(self) -> date:
        """A day in the period before."""
        return self.days.first - _ONE_DAY

    def steps(self) -> tuple[Days, ...]:
        """The days of a week or month. The weeks of a quarter, cut at its ends."""
        days = self.days
        borders = [days.first]
        while borders[-1] < days.after:
            here = borders[-1]
            step = _ONE_DAY
            if self.kind is PeriodKind.QUARTER:
                step = timedelta(days=7 - here.weekday())
            borders.append(min(here + step, days.after))
        return tuple(Days(first, after, days.zone) for first, after in pairwise(borders))

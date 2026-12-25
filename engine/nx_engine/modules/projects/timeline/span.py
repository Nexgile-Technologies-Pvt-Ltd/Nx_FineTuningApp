"""The stretch of time that is asked for, in whole days in UTC."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from ..periods import Days, Period, PeriodKind

DAY = timedelta(days=1)


def midnight(at: datetime) -> datetime:
    """The start of its day in UTC."""
    return at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


@dataclass(frozen=True, slots=True, kw_only=True)
class Asked:
    line_id: str
    project_id: str
    since: datetime
    until: datetime
    """Now, or the end of the last day. The day of now is not over, so no panel shows it."""

    @property
    def whole_until(self) -> datetime:
        return midnight(self.until)

    def days(self) -> Iterator[datetime]:
        day = self.since
        while day < self.whole_until:
            yield day
            day += DAY

    def period(self) -> Period:
        """The same days for the savings, which are worked out day by day."""
        days = Days(self.since.date(), self.whole_until.date(), ZoneInfo("UTC"))
        return Period(PeriodKind.MONTH, days)

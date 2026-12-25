"""A calendar month in UTC, the same as in the budgets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from nx_engine.contracts.cost import CostError

_NAMES = (
    *("January", "February", "March", "April", "May", "June"),
    *("July", "August", "September", "October", "November", "December"),
)


@dataclass(frozen=True, slots=True, order=True)
class Month:
    year: int
    number: int

    @classmethod
    def of(cls, at: datetime) -> Month:
        at = at.astimezone(UTC)
        return cls(at.year, at.month)

    @classmethod
    def read(cls, text: str) -> Month:
        found = re.fullmatch(r"([1-9]\d{3})-(0[1-9]|1[0-2])", text)
        if found is None:
            raise CostError(
                "month_not_clear",
                f"“{text[:40]}” is not a month.",
                "Write the year and the month, such as 2026-12.",
            )
        return cls(int(found[1]), int(found[2]))

    @property
    def start(self) -> datetime:
        return datetime(self.year, self.number, 1, tzinfo=UTC)

    @property
    def end(self) -> datetime:
        """The first moment that does not belong to it."""
        return self.next().start

    @property
    def last_day(self) -> date:
        return (self.end - timedelta(days=1)).date()

    def next(self) -> Month:
        return Month(self.year + self.number // 12, self.number % 12 + 1)

    def before(self) -> Month:
        return Month.of(self.start - timedelta(days=1))

    def __str__(self) -> str:
        return f"{self.year:04}-{self.number:02}"

    @property
    def words(self) -> str:
        return f"{_NAMES[self.number - 1]} {self.year}"


def day_in_words(day: date) -> str:
    return f"{day.day} {_NAMES[day.month - 1]} {day.year}"

"""Which answers are checked, and when.

A line often gets the same answer again, by hand or because a price has moved. These answers say one
thing, so they are one case. Otherwise a click on "Get the answer" would make the report look surer.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nx_engine.contracts.fit import Verdict

CHECK_AFTER = timedelta(days=90)
"""Proposed. It is long enough for a training, a release and at least one whole month of answers."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Given:
    """What the report needs of an answer."""

    id: str
    line_id: str
    verdict: Verdict
    decided_at: datetime
    rules_version: str
    headline: str


@dataclass(slots=True, kw_only=True)
class Case:
    """An answer, with those that said the same before its check date."""

    first: Given
    again: list[Given] = field(default_factory=list)
    replaced_by: Given | None = None
    """A newer answer that says something else, or that newer rules gave. It ends the case."""

    @property
    def check_at(self) -> datetime:
        return self.first.decided_at + CHECK_AFTER

    @property
    def until(self) -> datetime:
        """What happened up to here counts."""
        return self.replaced_by.decided_at if self.replaced_by else self.check_at

    @property
    def verdict_ids(self) -> tuple[str, ...]:
        return (self.first.id, *(one.id for one in self.again))


def cases_of(answers: Iterable[Given]) -> list[Case]:
    """The cases of one line. ``answers`` are its answers, the oldest first."""
    found: list[Case] = []
    for one in answers:
        last = found[-1] if found else None
        if last is not None and one.decided_at < last.check_at:
            first = last.first
            if (one.verdict, one.rules_version) == (first.verdict, first.rules_version):
                last.again.append(one)
                continue
            last.replaced_by = one
        found.append(Case(first=one))
    return found

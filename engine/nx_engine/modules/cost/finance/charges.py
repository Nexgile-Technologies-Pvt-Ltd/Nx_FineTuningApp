"""Which entries of the ledger belong to a month, and their sums.

A closed month holds what the ledger knew when it was closed. An entry that comes later goes into
the first month that is still open, whenever it occurred. So each entry is in one month only, and
the months together are the ledger.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, case, func, not_, or_, select
from sqlalchemy.orm import Session, aliased

from nx_engine.contracts.cost import Activity
from nx_engine.contracts.pricing import PICOS_PER_MICRO, Money

from ..models import EntryRow
from .month import Month

type Where = Sequence[ColumnElement[bool]]

_OWNERS = (
    EntryRow.business_unit,
    EntryRow.cost_centre,
    EntryRow.project_id,
    EntryRow.line_id,
    EntryRow.activity,
)


@dataclass(frozen=True, slots=True)
class Closing:
    """A closed month: the entries up to this one, and up to the end of this month, are final."""

    month: Month
    through: int

    @property
    def final(self) -> ColumnElement[bool]:
        """What this month and the ones before it hold."""
        return and_(EntryRow.occurred_at < self.month.end, EntryRow.sequence <= self.through)


@dataclass(frozen=True, slots=True)
class Part:
    """The entries of one month."""

    month: Month
    before: Closing | None
    """The month before, when it is closed."""
    through: int | None = None
    """The last entry that was there when this month was closed."""
    takes_late: bool = True
    """False for a month that has to wait for an earlier one: late entries go to the earlier one."""

    @property
    def where(self) -> Where:
        found = [EntryRow.occurred_at < self.month.end]
        if self.through is not None:
            found.append(EntryRow.sequence <= self.through)
        if not self.takes_late:
            found.append(EntryRow.occurred_at >= self.month.start)
        elif self.before is not None:
            found.append(not_(self.before.final))
        return found

    @property
    def late(self) -> Where:
        """What occurred in an earlier month."""
        return [*self.where, EntryRow.occurred_at < self.month.start]


@dataclass(slots=True)
class Charge:
    original_month: Month
    business_unit: str | None
    cost_centre: str | None
    project_id: str | None
    line_id: str | None
    activity: Activity
    currency: str | None = None
    picos: int = 0
    entries: int = 0
    corrections: int = 0
    open_entries: int = 0

    @property
    def amount(self) -> Money | None:
        return Money.from_picos(self.picos, self.currency) if self.currency else None

    @property
    def is_unknown(self) -> bool:
        """None of it has a price. That is not the same as free."""
        return self.currency is None and self.open_entries > 0 and self.open_entries == self.entries


@dataclass(slots=True)
class Sum:
    """The sum of some entries. Currencies stay apart."""

    picos: dict[str, int] = field(default_factory=dict)
    entries: int = 0
    corrections: int = 0
    open_entries: int = 0

    @property
    def amounts(self) -> list[Money]:
        return [
            Money.from_picos(picos, currency)
            for currency, picos in sorted(self.picos.items())
            if picos
        ]


@dataclass(frozen=True, slots=True)
class _Added:
    """The sum of the entries of one owner in one currency. Free ones and open ones have none."""

    owner: tuple[Any, ...]
    currency: str | None
    picos: int
    entries: int
    corrections: int
    open_entries: int


def last_sequence(session: Session) -> int:
    return session.scalar(select(func.coalesce(func.max(EntryRow.sequence), 0))) or 0


def first_time(session: Session, where: Where = ()) -> datetime | None:
    return session.scalar(select(func.min(EntryRow.occurred_at)).where(*where))


def read_sum(session: Session, where: Where, through: int | None = None) -> Sum:
    found = Sum()
    for added in _add_up(session, where, through):
        if added.currency is not None:
            found.picos[added.currency] = added.picos
        found.entries += added.entries
        found.corrections += added.corrections
        found.open_entries += added.open_entries
    return found


def read_charges(session: Session, part: Part) -> list[Charge]:
    """The rows of the file, always in the same order."""
    found: list[Charge] = []
    for month in _months(session, part.where):
        rows: dict[tuple[Any, ...], dict[str | None, Charge]] = {}
        inside = [
            *part.where,
            EntryRow.occurred_at >= month.start,
            EntryRow.occurred_at < month.end,
        ]
        for added in _add_up(session, inside, part.through, _OWNERS):
            business_unit, cost_centre, project_id, line_id, activity = added.owner
            rows.setdefault(added.owner, {})[added.currency] = Charge(
                original_month=month,
                business_unit=business_unit,
                cost_centre=cost_centre,
                project_id=project_id,
                line_id=line_id,
                activity=Activity(activity),
                currency=added.currency,
                picos=added.picos,
                entries=added.entries,
                corrections=added.corrections,
                open_entries=added.open_entries,
            )
        for owner in sorted(rows, key=lambda key: [(part is None, part or "") for part in key]):
            found += _one_row_for_each_currency(rows[owner])
    return found


def _one_row_for_each_currency(rows: dict[str | None, Charge]) -> Iterator[Charge]:
    """Costs that are free or have no price have no currency. They are counted in the first row."""
    without = rows.pop(None, None)
    paid = [rows[currency] for currency in sorted(rows, key=str)]
    if without is not None and paid:
        paid[0].entries += without.entries
        paid[0].corrections += without.corrections
        paid[0].open_entries += without.open_entries
    elif without is not None:
        paid = [without]
    yield from paid


def _months(session: Session, where: Where) -> Iterator[Month]:
    """The months in which some of these entries occurred, oldest first."""
    at = first_time(session, where)
    while at is not None:
        month = Month.of(at)
        yield month
        at = first_time(session, [*where, EntryRow.occurred_at >= month.end])


def _add_up(
    session: Session, where: Where, through: int | None, owners: Sequence[Any] = ()
) -> Iterator[_Added]:
    """Add up in the database, with whole numbers only."""
    has_amount = or_(EntryRow.amount_micros != 0, EntryRow.amount_picos != 0)
    correction = aliased(EntryRow)
    corrected = select(correction.id).where(correction.corrects == EntryRow.id)
    if through is not None:
        corrected = corrected.where(correction.sequence <= through)
    is_first = EntryRow.corrects.is_(None)
    still_open = and_(is_first, EntryRow.amount_micros.is_(None), ~corrected.exists())
    # The currency is worked out first and grouped afterwards. PostgreSQL does not see that the
    # same expression in both places is the same.
    each = (
        select(
            *(owner.label(f"owner_{n}") for n, owner in enumerate(owners)),
            case((has_amount, EntryRow.currency), else_=None).label("in_currency"),
            EntryRow.amount_micros.label("micros"),
            EntryRow.amount_picos.label("picos"),
            case((is_first, 1), else_=0).label("entries"),
            case((is_first, 0), else_=1).label("corrections"),
            case((still_open, 1), else_=0).label("open_entries"),
        )
        .where(*where)
        .subquery()
    )
    keys = [*(each.c[f"owner_{n}"] for n in range(len(owners))), each.c.in_currency]
    sums = ("micros", "picos", "entries", "corrections", "open_entries")
    query = select(*keys, *(func.coalesce(func.sum(each.c[name]), 0) for name in sums))
    count = len(owners)
    for row in session.execute(query.group_by(*keys)):
        in_currency, micros, picos, entries, corrections, open_entries = row[count:]
        yield _Added(
            owner=tuple(row[:count]),
            currency=in_currency,
            picos=int(micros) * PICOS_PER_MICRO + int(picos),
            entries=int(entries),
            corrections=int(corrections),
            open_entries=int(open_entries),
        )


# --------------------------------------------------------------------------- training runs


@dataclass(frozen=True, slots=True)
class PaidRun:
    """A training run that cost something. It belongs to the month of its first cost."""

    job_id: str
    project_id: str | None
    line_id: str | None
    first_cost_at: datetime


def read_runs(session: Session, part: Part) -> list[PaidRun]:
    first = (
        select(func.min(EntryRow.sequence))
        .where(EntryRow.activity == Activity.TRAINING.value, EntryRow.job_id.is_not(None))
        .group_by(EntryRow.job_id)
    )
    rows = session.scalars(
        select(EntryRow)
        .where(EntryRow.sequence.in_(first), *part.where)
        .order_by(EntryRow.occurred_at, EntryRow.sequence)
    )
    return [
        PaidRun(row.job_id, row.project_id, row.line_id, row.occurred_at)
        for row in rows
        if row.job_id is not None
    ]


def owners_seen(session: Session) -> Mapping[str, set[str]]:
    """The business units and cost centres that the ledger knows."""
    return {
        name: {value for value in session.scalars(select(column).distinct()) if value}
        for name, column in (
            ("business_unit", EntryRow.business_unit),
            ("cost_centre", EntryRow.cost_centre),
        )
    }

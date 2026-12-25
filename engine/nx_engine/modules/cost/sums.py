"""Adds up the ledger, also when it holds millions of entries (NFR-8).

Every entry has its part in a total, and so has every correction: the amount that it adds, and that an entry is
no longer open. So a total is a plain sum, and sums of sums are right too. The ledger never changes, and
therefore no running sum ever has to be taken back.

Each time 10,000 more entries are there, they are added up by the hour. A total then reads the sums of the full
hours, the entries at both ends of the period, and the newest entries, which are in no sum yet.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Select,
    and_,
    case,
    cast,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
)
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from nx_engine.contracts.cost import Basis, CostFilter
from nx_engine.core import db
from nx_engine.core.sql import start_of_hour

from .models import EntryRow, SummedRow, SumRow

log = logging.getLogger(__name__)

GROUP = 10_000
"""Entries for each group of sums. A total reads at most as many entries that are in no sum yet (proposed)."""
SETTLED = timedelta(minutes=10)
"""PostgreSQL gives out the numbers of the entries before they are saved, so an entry can appear after one with a
higher number. The sums wait this long before they go past it (proposed)."""
LOOK_EVERY = 60.0
"""Seconds (proposed)."""
ONLY = 1
"""The only row of ``SummedRow``."""

OWNERS = (
    "activity",
    "project_id",
    "line_id",
    "job_id",
    "agent_id",
    "business_unit",
    "cost_centre",
    "item",
    "idle",
    "currency",
)
NUMBERS = (
    "priced",
    "amount_micros",
    "amount_picos",
    "entries",
    "open_entries",
    "estimated_entries",
    "input_tokens",
    "output_tokens",
    "gpu_seconds",
)


def _one_if(condition: ColumnElement[bool]) -> ColumnElement[int]:
    return case((condition, 1), else_=0)


def _numbers_of_an_entry() -> dict[str, Any]:
    """What one row of the ledger adds to a total. A correction has the owner and the time of the entry that it
    corrects, and the first one takes back that the entry was open or estimated."""
    is_entry = EntryRow.corrects.is_(None)
    first, earlier = aliased(EntryRow), aliased(EntryRow)

    def until_corrected(condition: Callable[[Any], ColumnElement[bool]]) -> ColumnElement[int]:
        was_so = exists().where(first.id == EntryRow.corrects, condition(first))
        again = exists().where(
            earlier.corrects == EntryRow.corrects, earlier.sequence < EntryRow.sequence
        )
        return case(
            (is_entry, _one_if(condition(EntryRow))),
            (and_(was_so, ~again), -1),
            else_=0,
        )

    def of_entries(value: Any) -> Any:
        return case((is_entry, func.coalesce(value, 0)), else_=0)

    return {
        "priced": _one_if(or_(EntryRow.amount_micros != 0, EntryRow.amount_picos != 0)),
        "amount_micros": func.coalesce(EntryRow.amount_micros, 0),
        "amount_picos": func.coalesce(EntryRow.amount_picos, 0),
        "entries": _one_if(is_entry),
        "open_entries": until_corrected(lambda row: row.amount_micros.is_(None)),
        "estimated_entries": until_corrected(lambda row: row.basis == Basis.ESTIMATED.value),
        "input_tokens": of_entries(EntryRow.input_tokens),
        "output_tokens": of_entries(EntryRow.output_tokens),
        "gpu_seconds": of_entries(EntryRow.gpu_count * EntryRow.gpu_time),
    }


def _total(value: Any) -> ColumnElement[int]:
    return cast(func.sum(value), BigInteger)


@dataclass(frozen=True, slots=True)
class _Place:
    """A part of the ledger, as entries or as sums."""

    table: type[EntryRow | SumRow]
    chosen: CostFilter
    which: ColumnElement[bool] | None = None


type Conditions = Callable[[CostFilter, Any], list[ColumnElement[bool]]]


def add_up(
    session: Session,
    column: InstrumentedAttribute[Any] | None,
    chosen: CostFilter | None,
    conditions: Conditions,
) -> dict[tuple[str | None, str | None], dict[str, int]]:
    """The numbers for each value of the column and each currency. Without a column, that value is None."""
    found: dict[tuple[str | None, str | None], dict[str, int]] = {}
    for place in _places(session, chosen or CostFilter()):
        table = place.table
        name = getattr(table, column.key) if column is not None else literal(None)
        numbers = (
            _numbers_of_an_entry()
            if table is EntryRow
            else {number: getattr(table, number) for number in NUMBERS}
        )
        keys: list[Any] = [name, table.currency] if column is not None else [table.currency]
        query: Select[Any] = (
            select(*keys, *(_total(numbers[number]) for number in NUMBERS))
            .where(*conditions(place.chosen, table))
            .group_by(*keys)
        )
        if place.which is not None:
            query = query.where(place.which)
        for row in session.execute(query):
            *names, currency = row[: len(keys)]
            key = (names[0] if names else None, currency)
            sums = found.setdefault(key, dict.fromkeys(NUMBERS, 0))
            for number, value in zip(NUMBERS, row[len(keys) :], strict=True):
                sums[number] += int(value or 0)
    return found


def _places(session: Session, chosen: CostFilter) -> Sequence[_Place]:
    """What to read for a total. Together, these places have each entry once."""
    done = _position(session)
    first = _full_hour(chosen.start + _ALMOST_AN_HOUR) if chosen.start is not None else None
    last = _full_hour(chosen.end) if chosen.end is not None else None
    only_in_entries = chosen.known_at is not None or chosen.open_only
    if only_in_entries or not done or (first and last and first >= last):
        return [_Place(EntryRow, chosen)]
    found = [
        # A group that was added a moment ago is not read, because its entries still are.
        _Place(SumRow, replace(chosen, start=first, end=last), SumRow.position <= done),
        _Place(EntryRow, chosen, EntryRow.sequence > done),
    ]
    if chosen.start != first:
        found.append(_Place(EntryRow, replace(chosen, end=first), EntryRow.sequence <= done))
    if chosen.end != last:
        found.append(_Place(EntryRow, replace(chosen, start=last), EntryRow.sequence <= done))
    return found


_ALMOST_AN_HOUR = timedelta(hours=1) - timedelta.resolution


def _full_hour(moment: datetime) -> datetime:
    """The last full hour in UTC up to this moment."""
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _position(session: Session) -> int:
    row = session.get(SummedRow, ONLY)
    return row.position if row is not None else 0


# --------------------------------------------------------------------------- the running sums


def catch_up(now: datetime, *, may_go_on: Callable[[], bool] = lambda: True) -> None:
    """Safe at any time, also after a crash: the sums and how far they go are saved together."""
    while may_go_on() and _add_group(now):
        pass


def _add_group(now: datetime) -> bool:
    """True when there may be more."""
    with db.read_session() as session:
        new = select(EntryRow.sequence, EntryRow.recorded_at)
        new = new.where(EntryRow.sequence > _position(session)).order_by(EntryRow.sequence)
        last = session.execute(new.offset(GROUP - 1).limit(1)).first()
        if last is None or last.recorded_at > now - SETTLED:
            return False
    with db.session() as session:
        done = _position(session)
        hour = start_of_hour(EntryRow.occurred_at)
        owners = [getattr(EntryRow, name) for name in OWNERS]
        numbers = _numbers_of_an_entry()
        sums = (
            select(
                cast(literal(last.sequence), BigInteger),
                hour,
                *owners,
                *(_total(numbers[name]) for name in NUMBERS),
            )
            .where(EntryRow.sequence > done, EntryRow.sequence <= last.sequence)
            .group_by(hour, *owners)
        )
        names = ["position", "occurred_at", *OWNERS, *NUMBERS]
        session.execute(insert(SumRow).from_select(names, sums))
        session.merge(SummedRow(id=ONLY, position=last.sequence))
    return True


class Keeper:
    """Adds up what is new, while the workspace is open."""

    def __init__(self, now: Callable[[], datetime]) -> None:
        self._now = now
        self._stopping = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._work, name="cost_sums", daemon=True).start()

    def stop(self) -> None:
        self._stopping.set()

    def _work(self) -> None:
        while not self._stopping.wait(LOOK_EVERY):
            try:
                catch_up(self._now(), may_go_on=lambda: not self._stopping.is_set())
            except Exception:  # every total is right without it, and slower
                log.exception("The ledger has no new running sums")

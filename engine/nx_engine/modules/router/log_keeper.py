"""Lets a time limit of the admin end the decision log, one month of a project at a time (ADM-10).

The log also gets smaller by itself, see ``log_history``: then the requests become sums. After
a time limit nothing is left, no sums either. The costs stay in the ledger of ``cost``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.security import AuditCategory, DataKind, StoredItem
from nx_engine.modules.router.log_history import GROUP, forget_explanations
from nx_engine.modules.router.log_sums import locked
from nx_engine.modules.router.models import (
    GATEWAY_ROW,
    DecisionRow,
    GatewayRow,
    LogHourRow,
    LogSumRow,
    ShadowAnswerRow,
)
from nx_engine.modules.router.parts import Parts

_BEGINNING = datetime(1970, 1, 1, tzinfo=UTC)

type _Table = type[DecisionRow | LogHourRow | LogSumRow | ShadowAnswerRow]


@dataclass(frozen=True, slots=True)
class _Month:
    """Of one project."""

    project_id: str
    start: datetime

    @property
    def end(self) -> datetime:
        """Its time begins to run here, so that the month goes as a whole."""
        return _start_of_month(self.start + timedelta(days=32))

    @property
    def id(self) -> str:
        return f"{self.start:%Y-%m}/{self.project_id}"

    @classmethod
    def of(cls, item: StoredItem) -> _Month:
        month, _, project_id = item.id.partition("/")
        return cls(project_id, datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC))

    def has(self, table: _Table) -> ColumnElement[bool]:
        in_it = (table.at >= self.start) & (table.at < self.end)
        return (table.project_id == self.project_id) & in_it


class LogKeeper:
    module = "router"
    kinds: Sequence[DataKind] = (DataKind.LOG,)

    def __init__(self, parts: Parts) -> None:
        self._parts = parts

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        """A month of which the ledger does not have every cost yet waits for it."""
        if project_id is None:
            return
        since = _BEGINNING
        while (month := self._next(project_id, since)) is not None and month.end < moment:
            since = month.end
            with self._parts.read_session() as session:
                waits = _count(session, month.has(DecisionRow) & ~_has_ledger(session))
            if not waits:
                name = f"The decision log of the router, {month.start:%Y-%m}"
                yield StoredItem(
                    kind=kind, id=month.id, name=name, project_id=project_id, since=month.end
                )

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        month, gone = _Month.of(item), 0
        while count := self._delete_group(month):
            gone += count
        with self._parts.session() as session:
            booked = month.has(ShadowAnswerRow) & ShadowAnswerRow.is_booked
            session.execute(delete(ShadowAnswerRow).where(booked))
            for table in (LogHourRow, LogSumRow):
                session.execute(delete(table).where(month.has(table)))
            forget_explanations(session)
            self._parts.security.audit.record(
                "router.log_deleted",
                "decision_log",
                "decision_log",
                {"entries": gone, "month": f"{month.start:%Y-%m}"},
                category=AuditCategory.CHANGE,
                project_id=month.project_id,
                session=session,
            )

    def _delete_group(self, month: _Month) -> int:
        """Between two groups other writers get their turn."""
        with self._parts.session() as session:
            locked(session)
            some = (
                select(DecisionRow.position)
                .where(month.has(DecisionRow), _has_ledger(session))
                .limit(GROUP)
            )
            gone = session.execute(delete(DecisionRow).where(DecisionRow.position.in_(some)))
            return int(gone.rowcount)  # type: ignore[attr-defined]

    def left_of(self, item: StoredItem) -> Sequence[str]:
        month = _Month.of(item)
        with self._parts.read_session() as session:
            found = {
                "requests in the decision log": _count(session, month.has(DecisionRow)),
                "hours with sums of requests": sum(
                    _count(session, month.has(table), table) for table in (LogHourRow, LogSumRow)
                ),
                "answers in shadow, without a text": _count(
                    session, month.has(ShadowAnswerRow), ShadowAnswerRow
                ),
            }
        return [f"{count:,} {what}." for what, count in found.items() if count]

    def _next(self, project_id: str, since: datetime) -> _Month | None:
        """The first month from this moment on in which something is stored."""
        tables: tuple[_Table, ...] = (DecisionRow, LogHourRow, LogSumRow, ShadowAnswerRow)
        with self._parts.read_session() as session:
            first = [
                session.scalar(
                    select(func.min(table.at)).where(
                        table.project_id == project_id, table.at >= since
                    )
                )
                for table in tables
            ]
        found = [at for at in first if at is not None]
        return _Month(project_id, _start_of_month(min(found))) if found else None


def _start_of_month(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _has_ledger(session: Session) -> ColumnElement[bool]:
    return DecisionRow.position <= session.get_one(GatewayRow, GATEWAY_ROW).ledger_position


def _count(
    session: Session,
    which: ColumnElement[bool],
    table: _Table = DecisionRow,
) -> int:
    return session.scalar(select(func.count()).select_from(table).where(which)) or 0

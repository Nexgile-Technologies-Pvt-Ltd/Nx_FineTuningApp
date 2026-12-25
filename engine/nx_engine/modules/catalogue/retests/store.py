"""Reads and writes the tables of the tests of new base models. It holds no rules of its own."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nx_engine.modules.catalogue.models import RetestRow, RetestScheduleRow

from .records import Retest, RetestSchedule, RetestState

OPEN = tuple(state for state in RetestState if state.is_open)


def save(session: Session, test: Retest) -> None:
    row = session.get(RetestRow, test.id)
    if row is None:
        row = RetestRow(id=test.id, line_id=test.line_id, project_id=test.project_id)
        session.add(row)
    row.state = test.state.value
    row.created_at, row.ended_at = test.created_at, test.ended_at
    row.body = test.model_dump_json()


def one(session: Session, test_id: str) -> Retest | None:
    row = session.get(RetestRow, test_id)
    return None if row is None else Retest.model_validate_json(row.body)


def of_line(session: Session, line_id: str) -> list[Retest]:
    """The newest first."""
    query = (
        select(RetestRow.body)
        .where(RetestRow.line_id == line_id)
        .order_by(RetestRow.created_at.desc(), RetestRow.id.desc())
    )
    return [Retest.model_validate_json(body) for body in session.scalars(query)]


def in_states(session: Session, states: Collection[RetestState] = OPEN) -> list[Retest]:
    """The oldest first."""
    query = (
        select(RetestRow.body)
        .where(RetestRow.state.in_([state.value for state in states]))
        .order_by(RetestRow.created_at, RetestRow.id)
    )
    return [Retest.model_validate_json(body) for body in session.scalars(query)]


def schedule(session: Session, line_id: str) -> RetestSchedule:
    row = session.get(RetestScheduleRow, line_id)
    return RetestSchedule() if row is None else RetestSchedule.model_validate_json(row.body)


def save_schedule(
    session: Session, line_id: str, project_id: str, schedule: RetestSchedule
) -> None:
    row = session.get(RetestScheduleRow, line_id)
    if row is None:
        row = RetestScheduleRow(line_id=line_id, project_id=project_id)
        session.add(row)
    row.next_at = schedule.next_at
    row.body = schedule.model_dump_json()


def due(session: Session, now: datetime) -> list[tuple[str, RetestSchedule]]:
    query = (
        select(RetestScheduleRow)
        .where(RetestScheduleRow.next_at <= now)
        .order_by(RetestScheduleRow.next_at)
    )
    return [
        (row.line_id, RetestSchedule.model_validate_json(row.body))
        for row in session.scalars(query)
    ]


def delete_line(session: Session, line_id: str) -> None:
    tables: Iterable[type[RetestRow | RetestScheduleRow]] = (RetestRow, RetestScheduleRow)
    for table in tables:
        session.execute(delete(table).where(table.line_id == line_id))

"""The run log of a model line: what ran, what started it, and how it ended (WS-5)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import LineEvent, Outcome, Stage, TriggerKind
from nx_engine.core import db
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from .models import LineRow, LogRow, RunRow, SessionRow

GAP = "The app was closed while this ran."
CLOSED_AT, CLOSED_AT_IS_KNOWN = "projects_closed_at", "projects_closed_at_is_known"
"""The details of the entry about a gap."""

CRASH = "The app stopped without a warning while this ran."


@dataclass(frozen=True, slots=True, kw_only=True)
class RunFilter:
    stage: Stage | None = None
    outcomes: Sequence[Outcome] = ()
    trigger: TriggerKind | None = None
    since: datetime | None = None
    until: datetime | None = None
    """Runs that started before this time."""


def add(session: Session, line: LineRow, event: LineEvent) -> LogRow:
    """Keep one entry, and bring the run that it belongs to up to date."""
    row = LogRow(
        id=new_id(),
        line_id=line.id,
        project_id=line.project_id,
        stage=event.stage.value,
        summary=event.summary,
        trigger_kind=event.trigger.kind.value,
        trigger_name=event.trigger.name,
        outcome=event.outcome.value,
        run_id=event.run_id,
        job_id=event.job_id,
        result_path=event.result_path,
        reason=event.reason,
        details=dict(event.details),
        at=event.at or utc_now(),
    )
    session.add(row)
    _sum_up(session, row)
    return row


def _sum_up(session: Session, entry: LogRow) -> None:
    run = None
    if entry.run_id is not None:
        run = session.scalar(
            sa.select(RunRow).where(RunRow.line_id == entry.line_id, RunRow.run_id == entry.run_id)
        )
    is_open = entry.outcome == Outcome.STARTED.value
    if run is None:
        session.add(
            RunRow(
                id=entry.id,
                line_id=entry.line_id,
                run_id=entry.run_id,
                stage=entry.stage,
                summary=entry.summary,
                trigger_kind=entry.trigger_kind,
                trigger_name=entry.trigger_name,
                outcome=entry.outcome,
                job_id=entry.job_id,
                result_path=entry.result_path,
                reason=entry.reason,
                started_at=entry.at,
                changed_at=entry.at,
                ended_at=None if is_open else entry.at,
            )
        )
        return
    run.job_id = entry.job_id or run.job_id
    run.result_path = entry.result_path or run.result_path
    run.started_at = min(run.started_at, entry.at)
    # A note about a run does not change how it stands.
    is_news = entry.outcome != Outcome.INFO.value or run.outcome == Outcome.INFO.value
    # The start can arrive after the end, when two threads write at the same time.
    if is_news and entry.at >= run.changed_at:
        run.outcome = entry.outcome
        run.summary = entry.summary
        run.reason = entry.reason
        run.ended_at = None if is_open else entry.at
        run.changed_at = entry.at


def runs(line_id: str, page: PageRequest, wanted: RunFilter) -> Page[RunRow]:
    """The runs and notes of one line, newest first."""
    query = sa.select(RunRow).where(RunRow.line_id == line_id)
    if wanted.stage:
        query = query.where(RunRow.stage == wanted.stage.value)
    if wanted.outcomes:
        query = query.where(RunRow.outcome.in_([one.value for one in wanted.outcomes]))
    if wanted.trigger:
        query = query.where(RunRow.trigger_kind == wanted.trigger.value)
    if wanted.since:
        query = query.where(RunRow.started_at >= wanted.since)
    if wanted.until:
        query = query.where(RunRow.started_at < wanted.until)
    with db.read_session() as session:
        return db.paginate(session, query, page, key=RunRow.id, newest_first=True)


def entries(line_id: str, run: str) -> list[LogRow]:
    """Every entry of one run, oldest first. `run` is the ID of its row in the list."""
    with db.read_session() as session:
        row = session.get(RunRow, run)
        if row is None or row.line_id != line_id:
            return []
        same = LogRow.id == row.id
        if row.run_id is not None:
            same = sa.and_(LogRow.line_id == line_id, LogRow.run_id == row.run_id)
        return list(session.scalars(sa.select(LogRow).where(same).order_by(LogRow.at, LogRow.id)))


# --- While the app is closed -----------------------------------------------------------------------


def app_opened() -> str:
    """Write into every unfinished run that the app was closed, and return the ID of this session.

    Whether a run goes on, starts again or is lost is for its own module to say. This only shows the gap.
    """
    now = utc_now()
    with db.session() as session:
        last = session.scalar(sa.select(SessionRow).order_by(SessionRow.id.desc()).limit(1))
        opened = SessionRow(id=new_id(), opened_at=now, closed_at=None)
        session.add(opened)
        if last is None:
            return opened.id
        crashed = last.closed_at is None
        for run in session.scalars(
            sa.select(RunRow).where(
                RunRow.outcome == Outcome.STARTED.value, RunRow.run_id.is_not(None)
            )
        ):
            line = session.get_one(LineRow, run.line_id)
            closed = last.closed_at or max(run.changed_at, last.opened_at)
            session.add(
                LogRow(
                    id=new_id(),
                    line_id=line.id,
                    project_id=line.project_id,
                    stage=run.stage,
                    summary=CRASH if crashed else GAP,
                    trigger_kind=run.trigger_kind,
                    trigger_name=run.trigger_name,
                    outcome=Outcome.INFO.value,
                    run_id=run.run_id,
                    details={
                        CLOSED_AT: closed.isoformat(),
                        CLOSED_AT_IS_KNOWN: not crashed,
                    },
                    at=now,
                )
            )
        return opened.id


def app_closes(session_id: str) -> None:
    with db.session() as session:
        if opened := session.get(SessionRow, session_id):
            opened.closed_at = utc_now()

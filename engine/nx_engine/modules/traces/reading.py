"""Gives out what is stored, and never a trace whose time is over."""

from __future__ import annotations

import base64
import json
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, func, select, tuple_
from sqlalchemy.orm import Session

from nx_engine.contracts.traces import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    AgentTrace,
    AnswerState,
    CaseSide,
    ConsentBasis,
    InvalidTraceFilterError,
    LeftOut,
    Opinion,
    Origin,
    TraceCounts,
    TraceFilter,
    TraceNotFoundError,
    TracePage,
)
from nx_engine.modules.traces.forgetting import is_shown
from nx_engine.modules.traces.models import ConversationRow, LeftOutRow, TraceRow
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.shape import from_row


class Reading:
    def __init__(self, ports: Ports) -> None:
        self._ports = ports

    def page(
        self,
        where: TraceFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> TracePage:
        if not 1 <= limit <= MAX_LIMIT:
            raise InvalidTraceFilterError(f"A page can have from 1 to {MAX_LIMIT} traces.")
        query = select(TraceRow).where(*fits(where or TraceFilter(), self._ports.now()))
        if cursor is not None:
            query = query.where(tuple_(TraceRow.at, TraceRow.id) < tuple_(*place_of(cursor)))
        query = query.order_by(TraceRow.at.desc(), TraceRow.id.desc()).limit(limit + 1)
        with self._ports.read_session() as session:
            rows = list(session.scalars(query))
            sides = _sides(session, {row.conversation_id for row in rows})
        items = [trace_of(row, sides[row.conversation_id]) for row in rows[:limit]]
        return TracePage(
            items=items, next_cursor=cursor_at(items[-1]) if len(rows) > limit else None
        )

    def one(self, trace_id: str) -> AgentTrace:
        return self.with_side(self.row(trace_id))

    def with_side(self, row: TraceRow) -> AgentTrace:
        with self._ports.read_session() as session:
            sides = _sides(session, [row.conversation_id])
        return trace_of(row, sides[row.conversation_id])

    def row(self, trace_id: str) -> TraceRow:
        with self._ports.read_session() as session:
            query = select(TraceRow).where(TraceRow.id == trace_id, is_shown(self._ports.now()))
            row = session.scalar(query)
        if row is None:
            raise TraceNotFoundError("This trace is not here any more.")
        return row

    def some(self, trace_ids: Sequence[str]) -> dict[str, AgentTrace]:
        """Those of them that are still here, by their ID."""
        query = select(TraceRow).where(TraceRow.id.in_(trace_ids), is_shown(self._ports.now()))
        with self._ports.read_session() as session:
            rows = list(session.scalars(query))
            sides = _sides(session, {row.conversation_id for row in rows})
        return {row.id: trace_of(row, sides[row.conversation_id]) for row in rows}

    def choices(self, project_id: str) -> dict[str, list[str]]:
        """The models, versions, lines and tasks that the traces of a project have."""
        found = {}
        with self._ports.read_session() as session:
            for name in ("model", "version_id", "line_id", "task"):
                column = getattr(TraceRow, name)
                query = (
                    select(column)
                    .where(
                        TraceRow.project_id == project_id,
                        column.is_not(None),
                        is_shown(self._ports.now()),
                    )
                    .group_by(column)
                    .order_by(func.count().desc(), column)
                    .limit(MAX_LIMIT)
                )
                found[name] = list(session.scalars(query))
        return found

    def conversation(self, conversation_id: str) -> list[tuple[str, datetime, str]]:
        """Its first 200 requests with their questions, the oldest first."""
        query = (
            select(TraceRow)
            .where(TraceRow.conversation_id == conversation_id, is_shown(self._ports.now()))
            .order_by(TraceRow.at, TraceRow.id)
            .limit(MAX_LIMIT)
        )
        with self._ports.read_session() as session:
            return [(it.id, it.at, it.question) for it in map(trace_of, session.scalars(query))]

    def counts(self, where: TraceFilter | None = None) -> TraceCounts:
        wanted = where or TraceFilter()
        query = select(LeftOutRow.reason, func.sum(LeftOutRow.count)).group_by(LeftOutRow.reason)
        if wanted.project_id is not None:
            query = query.where(LeftOutRow.project_id == wanted.project_id)
        if wanted.agent_id is not None:
            query = query.where(LeftOutRow.agent_id == wanted.agent_id)
        if wanted.since is not None:
            query = query.where(LeftOutRow.day >= wanted.since.astimezone(UTC).date().isoformat())
        if wanted.until is not None:
            query = query.where(LeftOutRow.day <= wanted.until.astimezone(UTC).date().isoformat())
        with self._ports.read_session() as session:
            stored = session.scalar(
                select(func.count()).select_from(TraceRow).where(*fits(wanted, self._ports.now()))
            )
            left_out: Mapping[LeftOut, int] = {
                LeftOut(reason): int(count) for reason, count in session.execute(query)
            }
        return TraceCounts(stored=stored or 0, left_out=left_out)


def fits(where: TraceFilter, now: datetime) -> list[ColumnElement[bool]]:
    found = [is_shown(now)]
    for name in ("project_id", "agent_id", "line_id", "version_id", "task", "model"):
        if (wanted := getattr(where, name)) is not None:
            found.append(getattr(TraceRow, name) == wanted)
    if where.since is not None:
        found.append(TraceRow.at >= where.since)
    if where.until is not None:
        found.append(TraceRow.at < where.until)
    if where.states:
        found.append(TraceRow.state.in_(where.states))
    if where.origins:
        found.append(TraceRow.origin.in_(where.origins))
    if where.opinions:
        found.append(TraceRow.opinion.in_(where.opinions))
    if where.sides:
        sides = select(ConversationRow.id).where(ConversationRow.side.in_(where.sides))
        if where.project_id is not None:
            sides = sides.where(ConversationRow.project_id == where.project_id)
        found.append(TraceRow.conversation_id.in_(sides))
    return found


def trace_of(row: TraceRow, side: CaseSide = CaseSide.FREE) -> AgentTrace:
    return AgentTrace(
        id=row.id,
        project_id=row.project_id,
        agent_id=row.agent_id,
        conversation_id=row.conversation_id,
        at=row.at,
        origin=Origin(row.origin),
        messages=tuple(from_row(message) for message in row.messages),
        answer=from_row(row.answer) if row.answer is not None else None,
        state=AnswerState(row.state),
        consent=ConsentBasis(row.consent),
        local_only=row.local_only,
        keep_until=row.keep_until,
        task=row.task,
        line_id=row.line_id,
        version_id=row.version_id,
        policy_version_id=row.policy_version_id,
        model=row.model,
        error_code=row.error_code,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        total_ms=row.total_ms,
        redactions=dict(row.redactions),
        redaction_version=row.redaction_version,
        side=side,
        opinion=Opinion(row.opinion) if row.opinion is not None else None,
    )


def _sides(session: Session, conversation_ids: Collection[str]) -> defaultdict[str, CaseSide]:
    found = select(ConversationRow.id, ConversationRow.side).where(
        ConversationRow.id.in_(conversation_ids)
    )
    # A conversation that was deleted a moment ago is not there.
    sides: defaultdict[str, CaseSide] = defaultdict(lambda: CaseSide.FREE)
    sides.update((id_, CaseSide(side)) for id_, side in session.execute(found))
    return sides


def cursor_at(last: AgentTrace | TraceRow) -> str:
    return base64.urlsafe_b64encode(json.dumps([last.at.isoformat(), last.id]).encode()).decode()


def place_of(cursor: str) -> tuple[datetime, str]:
    try:
        at, trace_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        moment = datetime.fromisoformat(at)
        if moment.tzinfo is None or not isinstance(trace_id, str):
            raise ValueError
    except (ValueError, TypeError):
        raise InvalidTraceFilterError("The next page of the list cannot be found.") from None
    return moment, trace_id

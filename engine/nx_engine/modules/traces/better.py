"""Better answers to stored requests, and the queue in which a person looks at them (TRC-4).

A person or a teacher writes them, or they come with feedback. Each is a row of its own beside
the trace, so the answer that the agent got never changes. None goes into a dataset before a
person has accepted it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, and_, func, or_, select, tuple_
from sqlalchemy.orm import Session

from nx_engine.contracts.traces import (
    Opinion,
    TraceNotFoundError,
    TracesError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.cleaning import clean_texts
from nx_engine.modules.traces.forgetting import is_shown
from nx_engine.modules.traces.models import BetterRow, FeedbackRow, SenderRow, TraceRow
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.reading import cursor_at, place_of

LONGEST_ANSWER = 100_000


class BetterWriter(StrEnum):
    PERSON = "person"
    """Somebody who works in this app."""
    FEEDBACK = "feedback"
    """Somebody who used the agent. It came by the API."""
    TEACHER = "teacher"


class BetterState(StrEnum):
    WAITING = "waiting"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class BetterAnswerError(TracesError):
    code = "traces.better_answer_not_possible"


class BetterAnswerNotFoundError(TracesError):
    code = "traces.better_answer_not_found"
    status = 404
    next_step = "Load the page again."


class BetterAnswerUsedError(TracesError):
    code = "traces.better_answer_used"
    status = 409
    next_step = "Change or leave out the row in the dataset."


@dataclass(frozen=True, slots=True)
class ToReview:
    """A stored request that waits for a person."""

    trace: TraceRow
    waiting: int
    """New answers that nobody has accepted or rejected."""
    is_mixed: bool
    """People gave opposite feedback."""


class Better:
    def __init__(self, ports: Ports) -> None:
        self._ports = ports

    # Writing

    def write(self, trace_id: str, text: str, *, accept: bool = False) -> BetterRow:
        """Somebody in the app writes a better answer. With ``accept`` it needs no other look."""
        text = text.strip()
        if not text:
            raise BetterAnswerError("The new answer is empty.", next_step="Write an answer.")
        project_id = self._trace_now(trace_id).project_id
        [cleaned] = clean_texts(self._ports.cleaner, project_id, [text])
        who = self._ports.security.identity.current().name
        with self._ports.session() as session:
            trace = trace_to_change(session, trace_id, self._ports.now())
            row = self.add(session, trace, cleaned, BetterWriter.PERSON, who)
            self._ports.security.audit.record(
                "traces.better_answer_written",
                "trace",
                trace_id,
                {"better_id": row.id, "accepted": accept},
                project_id=project_id,
                session=session,
            )
            if accept:
                self._accept(session, trace, row, None)
        return row

    def add_from_feedback(
        self, session: Session, trace: TraceRow, text: str, giver: str, name: str
    ) -> str:
        """The newest one of each person counts, as long as nobody has decided about it."""
        known = session.scalars(
            select(BetterRow)
            .where(BetterRow.trace_id == trace.id, BetterRow.giver == giver)
            .order_by(BetterRow.made_at.desc(), BetterRow.id.desc())
            .limit(1)
        ).first()
        if known is not None and known.text == text:
            return known.id
        if known is not None and known.state == BetterState.WAITING:
            known.text, known.made_at = text, self._ports.now()
            return known.id
        row = self.add(session, trace, text, BetterWriter.FEEDBACK, name)
        row.giver = giver
        return row.id

    def add(
        self, session: Session, trace: TraceRow, text: str, writer: BetterWriter, written_by: str
    ) -> BetterRow:
        """The text is clean already."""
        row = BetterRow(
            id=new_id(),
            project_id=trace.project_id,
            trace_id=trace.id,
            writer=writer,
            written_by=written_by,
            text=text,
            is_worse=False,
            state=BetterState.WAITING,
            made_at=self._ports.now(),
        )
        session.add(row)
        session.flush()
        return row

    # Deciding

    def decide(self, better_id: str, decision: BetterState, reason: str | None = None) -> BetterRow:
        words = " ".join((reason or "").split())[:200] or None
        with self._ports.session() as session:
            row = session.scalar(
                select(BetterRow).where(BetterRow.id == better_id).with_for_update()
            )
            if row is None:
                raise BetterAnswerNotFoundError("This answer is not here any more.")
            trace = trace_to_change(session, row.trace_id, self._ports.now())
            if row.state == decision:
                return row
            _check_not_used(row)
            if decision is BetterState.ACCEPTED:
                self._accept(session, trace, row, words)
            else:
                self._set(session, row, decision, words)
        return row

    def _accept(
        self, session: Session, trace: TraceRow, row: BetterRow, reason: str | None
    ) -> None:
        if row.is_worse and reason is None:
            raise BetterAnswerError(
                "A judge found this answer worse than that of the agent.",
                next_step="Write why you take it all the same.",
            )
        others = session.scalars(
            select(BetterRow).where(
                BetterRow.trace_id == trace.id,
                BetterRow.state == BetterState.ACCEPTED,
                BetterRow.id != row.id,
            )
        ).all()
        for other in others:
            _check_not_used(other)
            self._set(session, other, BetterState.REJECTED, "Another answer was accepted.")
        self._set(session, row, BetterState.ACCEPTED, reason)
        if trace.opinion_by is None:
            # Whoever takes a better answer has decided that the first one was weak.
            trace.opinion = Opinion.BAD
            trace.opinion_by, trace.opinion_at = row.decided_by, row.decided_at

    def _set(
        self, session: Session, row: BetterRow, decision: BetterState, reason: str | None
    ) -> None:
        row.state, row.reason = decision, reason
        is_open = decision is BetterState.WAITING
        row.decided_by = None if is_open else self._ports.security.identity.current().name
        row.decided_at = None if is_open else self._ports.now()
        self._ports.security.audit.record(
            "traces.better_answer_decided",
            "trace",
            row.trace_id,
            {
                "better_id": row.id,
                "decision": decision.value,
                "reason": reason,
                "judge_found_it_worse": row.is_worse,
            },
            project_id=row.project_id,
            session=session,
        )

    # Looking

    def of_trace(self, trace_id: str) -> Sequence[BetterRow]:
        """The newest first."""
        found = (
            select(BetterRow)
            .where(BetterRow.trace_id == trace_id)
            .order_by(BetterRow.made_at.desc(), BetterRow.id.desc())
        )
        with self._ports.read_session() as session:
            return session.scalars(found).all()

    def to_review(
        self, project_id: str, *, cursor: str | None = None, limit: int = 50
    ) -> tuple[Sequence[ToReview], str | None]:
        """The newest requests first, and where the next page begins."""
        waiting = (
            select(func.count())
            .where(BetterRow.trace_id == TraceRow.id, *_waits(project_id))
            .correlate(TraceRow)
            .scalar_subquery()
        )
        found = (
            select(TraceRow, waiting)
            .where(self._is_to_review(project_id))
            .order_by(TraceRow.at.desc(), TraceRow.id.desc())
            .limit(limit + 1)
        )
        if cursor is not None:
            found = found.where(tuple_(TraceRow.at, TraceRow.id) < tuple_(*place_of(cursor)))
        with self._ports.read_session() as session:
            rows = session.execute(found).all()
        items = [ToReview(row, count, _is_mixed(row)) for row, count in rows[:limit]]
        return items, cursor_at(items[-1].trace) if len(rows) > limit else None

    def count_to_review(self, project_id: str) -> int:
        with self._ports.read_session() as session:
            found = select(func.count(TraceRow.id)).where(self._is_to_review(project_id))
            return session.scalar(found) or 0

    def _is_to_review(self, project_id: str) -> ColumnElement[bool]:
        with_answer = select(BetterRow.trace_id).where(*_waits(project_id))
        return and_(
            TraceRow.project_id == project_id,
            is_shown(self._ports.now()),
            or_(
                TraceRow.id.in_(with_answer),
                and_(TraceRow.opinion == Opinion.MIXED, TraceRow.opinion_by.is_(None)),
            ),
        )

    def _trace_now(self, trace_id: str) -> TraceRow:
        with self._ports.read_session() as session:
            row = session.scalar(
                select(TraceRow).where(TraceRow.id == trace_id, is_shown(self._ports.now()))
            )
        if row is None:
            raise TraceNotFoundError("This trace is not here any more.")
        return row


def trace_to_change(session: Session, trace_id: str, now: datetime) -> TraceRow:
    """Nobody else can delete it until the session ends."""
    row = session.scalar(
        select(TraceRow).where(TraceRow.id == trace_id, is_shown(now)).with_for_update()
    )
    if row is None:
        raise TraceNotFoundError("This trace is not here any more.")
    return row


def feedback_counts(project_id: str) -> ColumnElement[bool]:
    """Not that of senders which look unusual, until a person has decided about them."""
    left_out = select(SenderRow.digest).where(
        SenderRow.project_id == project_id,
        SenderRow.unusual.is_not(None),
        or_(SenderRow.counts.is_(None), SenderRow.counts.is_(False)),
    )
    return and_(FeedbackRow.giver.not_in(left_out), FeedbackRow.key.not_in(left_out))


def _waits(project_id: str) -> tuple[ColumnElement[bool], ...]:
    """New answers that somebody has to look at."""
    counts = select(FeedbackRow.id).where(
        FeedbackRow.trace_id == BetterRow.trace_id,
        FeedbackRow.giver == BetterRow.giver,
        feedback_counts(project_id),
    )
    return (
        BetterRow.project_id == project_id,
        BetterRow.state == BetterState.WAITING,
        or_(BetterRow.giver.is_(None), counts.exists()),
    )


def _is_mixed(trace: TraceRow) -> bool:
    return trace.opinion == Opinion.MIXED and trace.opinion_by is None


def _check_not_used(row: BetterRow) -> None:
    if row.dataset_version_id is not None:
        raise BetterAnswerUsedError(f"This answer is in the dataset “{row.dataset_name}” already.")

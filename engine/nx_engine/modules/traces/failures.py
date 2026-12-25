"""Which answers went wrong, and why the app says so (TRC-7)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import ColumnElement, and_, func, or_, select, tuple_

from nx_engine.contracts.traces import AgentTrace, AnswerState, Opinion, TraceFilter
from nx_engine.modules.traces.models import GradeRow, TraceRow
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.reading import Reading, cursor_at, fits, place_of

LEAST = 30
"""With fewer failures there are no themes, only the list (proposed)."""
MOST = 5_000
"""One go takes the newest so many (proposed)."""


class FailureReason(StrEnum):
    RATED_BAD = "rated_bad"
    """People said that the answer was bad."""
    GRADED_BAD = "graded_bad"
    """A grader said so, and no person said that the answer was good."""
    CUT_OFF = "cut_off"
    NO_ANSWER = "no_answer"


class GraderDoubt(StrEnum):
    """Whether the grader was wrong, and not the model."""

    WAITING = "waiting"
    """Somebody thinks so. The person who owns the tests has not answered yet."""
    GRADER_WRONG = "grader_wrong"
    GRADER_RIGHT = "grader_right"


@dataclass(frozen=True, slots=True, kw_only=True)
class Failure:
    trace: AgentTrace
    reasons: tuple[FailureReason, ...]
    """Empty when somebody said since then that the answer was good."""
    grade: GradeRow | None


@dataclass(frozen=True, slots=True, kw_only=True)
class FailureNumbers:
    total: int
    by_reason: Mapping[FailureReason, int]
    """One answer can have several reasons."""

    @property
    def can_group(self) -> bool:
        return self.total >= LEAST


class Failures:
    def __init__(self, ports: Ports, reading: Reading) -> None:
        self._ports = ports
        self._reading = reading

    def numbers(self, where: TraceFilter) -> FailureNumbers:
        reasons = _reasons()
        counts = [func.count().filter(it) for it in (or_(*reasons.values()), *reasons.values())]
        query = select(*counts).select_from(TraceRow).where(*fits(where, self._ports.now()))
        with self._ports.read_session() as session:
            total, *by_reason = session.execute(query).one()
        return FailureNumbers(total=total, by_reason=dict(zip(reasons, by_reason, strict=True)))

    def page(
        self,
        where: TraceFilter,
        reason: FailureReason | None = None,
        *,
        cursor: str | None = None,
        limit: int,
    ) -> tuple[list[Failure], str | None]:
        """The newest first."""
        found = select(TraceRow).where(*fits(where, self._ports.now()), is_failure(reason))
        if cursor is not None:
            found = found.where(tuple_(TraceRow.at, TraceRow.id) < tuple_(*place_of(cursor)))
        found = found.order_by(TraceRow.at.desc(), TraceRow.id.desc()).limit(limit + 1)
        with self._ports.read_session() as session:
            rows = list(session.scalars(found))
        more = cursor_at(rows[limit - 1]) if len(rows) > limit else None
        return self.of([row.id for row in rows[:limit]]), more

    def of(self, trace_ids: Sequence[str]) -> list[Failure]:
        """Those of them that are still here, in the same order."""
        reasons = _reasons()
        query = select(TraceRow.id, *reasons.values()).where(TraceRow.id.in_(trace_ids))
        traces = self._reading.some(trace_ids)
        with self._ports.read_session() as session:
            found = {trace_id: tuple(is_so) for trace_id, *is_so in session.execute(query)}
            grades = {
                row.trace_id: row
                for row in session.scalars(select(GradeRow).where(GradeRow.trace_id.in_(trace_ids)))
            }
        return [
            Failure(
                trace=traces[it],
                reasons=tuple(why for why, is_so in zip(reasons, found[it], strict=True) if is_so),
                grade=grades.get(it),
            )
            for it in trace_ids
            if it in traces and it in found
        ]


def is_failure(reason: FailureReason | None = None) -> ColumnElement[bool]:
    reasons = _reasons()
    return or_(*reasons.values()) if reason is None else reasons[reason]


def _reasons() -> dict[FailureReason, ColumnElement[bool]]:
    is_good = and_(TraceRow.opinion.is_not(None), TraceRow.opinion == Opinion.GOOD)
    is_graded_bad = (
        select(GradeRow.trace_id)
        .where(
            GradeRow.trace_id == TraceRow.id,
            GradeRow.is_good.is_(False),
            or_(GradeRow.doubt.is_(None), GradeRow.doubt != GraderDoubt.GRADER_WRONG),
        )
        .exists()
    )
    return {
        FailureReason.RATED_BAD: and_(
            TraceRow.opinion.is_not(None), TraceRow.opinion == Opinion.BAD
        ),
        FailureReason.GRADED_BAD: and_(is_graded_bad, ~is_good),
        FailureReason.CUT_OFF: and_(TraceRow.state == AnswerState.CUT_OFF, ~is_good),
        FailureReason.NO_ANSWER: TraceRow.state == AnswerState.FAILED,
    }

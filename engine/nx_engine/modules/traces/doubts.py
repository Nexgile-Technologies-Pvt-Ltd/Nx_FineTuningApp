"""What graders say about stored answers, and what people say when a grader is wrong (TRC-7).

Then the failure is not one of the model, and training would not help. The person who owns the
tests decides, because the same grader also decides about new versions.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Select, func, select, tuple_

from nx_engine.contracts.traces import TOPIC_GRADER_DOUBTED, TraceGrade, TracesError
from nx_engine.modules.traces.failures import Failure, Failures, GraderDoubt
from nx_engine.modules.traces.forgetting import is_shown
from nx_engine.modules.traces.models import GradeRow, TraceRow
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.reading import cursor_at, place_of

LONGEST_NOTE = 500
MOST = 1_000
"""Answers in one go (proposed)."""


class NothingToDoubtError(TracesError):
    code = "traces.nothing_to_doubt"
    status = 409
    next_step = "Choose answers that a grader found bad."


@dataclass(frozen=True, slots=True, kw_only=True)
class GraderNumbers:
    """How often people doubted one grader, so that the owner of the tests sees which one to
    check."""

    grader: str
    name: str
    graded: int
    bad: int
    waiting: int
    wrong: int
    right: int


class Doubts:
    def __init__(self, ports: Ports, failures: Failures) -> None:
        self._ports = ports
        self._failures = failures

    def grade(self, trace_id: str) -> GradeRow | None:
        with self._ports.read_session() as session:
            return session.get(GradeRow, trace_id)

    def note_grade(self, trace_id: str, grade: TraceGrade) -> None:
        with self._ports.session() as session:
            shown = is_shown(self._ports.now())
            trace = session.scalar(
                select(TraceRow).where(TraceRow.id == trace_id, shown).with_for_update()
            )
            if trace is None:
                return
            row = session.get(GradeRow, trace_id)
            if row is None:
                row = GradeRow(trace_id=trace_id, project_id=trace.project_id)
                session.add(row)
            elif (row.grader, row.is_good) != (grade.grader, grade.is_good):
                # What people said was about another grade.
                row.doubt = row.doubt_note = row.doubted_by = row.answered_by = None
                row.doubted_at = row.answered_at = None
            row.grader, row.grader_name = grade.grader, grade.grader_name
            row.is_good, row.at = grade.is_good, self._ports.now()

    def doubt(self, project_id: str, trace_ids: Sequence[str], note: str = "") -> int:
        """Sends the grades to the owner of the tests. Gives how many wait there now that did not
        before. Raises NothingToDoubtError when no grader found one of these answers bad."""
        with self._ports.session() as session:
            rows = session.scalars(
                self._graded(project_id)
                .where(GradeRow.trace_id.in_(trace_ids), GradeRow.is_good.is_(False))
                .with_for_update()
            ).all()
            if not rows:
                raise NothingToDoubtError("No grader found one of these answers bad.")
            new = [row for row in rows if row.doubt is None]
            for row in new:
                row.doubt = GraderDoubt.WAITING
                row.doubt_note = note.strip()[:LONGEST_NOTE] or None
                row.doubted_by = self._ports.security.identity.current().name
                row.doubted_at = self._ports.now()
            if new:
                self._ports.security.audit.record(
                    "traces.grader_doubted",
                    "project",
                    project_id,
                    {"trace_count": len(new)},
                    project_id=project_id,
                    session=session,
                )
        if new:
            self._ports.publish(TOPIC_GRADER_DOUBTED, {"project_id": project_id, "count": len(new)})
        return len(new)

    def answer(self, project_id: str, trace_ids: Sequence[str], *, is_wrong: bool) -> int:
        """The owner of the tests says who is wrong. An earlier answer can be changed."""
        state = GraderDoubt.GRADER_WRONG if is_wrong else GraderDoubt.GRADER_RIGHT
        with self._ports.session() as session:
            rows = session.scalars(
                self._graded(project_id)
                .where(
                    GradeRow.trace_id.in_(trace_ids),
                    GradeRow.doubt.is_not(None),
                    GradeRow.doubt != state,
                )
                .with_for_update()
            ).all()
            for row in rows:
                row.doubt = state
                row.answered_by = self._ports.security.identity.current().name
                row.answered_at = self._ports.now()
            if rows:
                self._ports.security.audit.record(
                    "traces.grader_doubt_decided",
                    "project",
                    project_id,
                    {"trace_count": len(rows), "is_wrong": is_wrong},
                    project_id=project_id,
                    session=session,
                )
        return len(rows)

    def page(
        self,
        project_id: str,
        state: GraderDoubt = GraderDoubt.WAITING,
        *,
        cursor: str | None = None,
        limit: int,
    ) -> tuple[list[Failure], str | None]:
        """The newest answers first."""
        query = (
            select(TraceRow)
            .join(GradeRow, GradeRow.trace_id == TraceRow.id)
            .where(
                GradeRow.project_id == project_id,
                GradeRow.doubt == state,
                is_shown(self._ports.now()),
            )
        )
        if cursor is not None:
            query = query.where(tuple_(TraceRow.at, TraceRow.id) < tuple_(*place_of(cursor)))
        query = query.order_by(TraceRow.at.desc(), TraceRow.id.desc()).limit(limit + 1)
        with self._ports.read_session() as session:
            rows = list(session.scalars(query))
        more = cursor_at(rows[limit - 1]) if len(rows) > limit else None
        return self._failures.of([row.id for row in rows[:limit]]), more

    def numbers(self, project_id: str) -> list[GraderNumbers]:
        """The grader with the most doubts first."""

        def count(what: ColumnElement[bool], name: str) -> ColumnElement[int]:
            return func.count().filter(what).label(name)

        query = (
            select(
                GradeRow.grader,
                func.max(GradeRow.grader_name).label("name"),
                func.count().label("graded"),
                count(GradeRow.is_good.is_(False), "bad"),
                count(GradeRow.doubt == GraderDoubt.WAITING, "waiting"),
                count(GradeRow.doubt == GraderDoubt.GRADER_WRONG, "wrong"),
                count(GradeRow.doubt == GraderDoubt.GRADER_RIGHT, "right"),
            )
            .join(TraceRow, TraceRow.id == GradeRow.trace_id)
            .where(GradeRow.project_id == project_id, is_shown(self._ports.now()))
            .group_by(GradeRow.grader)
        )
        with self._ports.read_session() as session:
            found = [GraderNumbers(**row) for row in session.execute(query).mappings()]
        return sorted(found, key=lambda it: (-(it.waiting + it.wrong), it.name, it.grader))

    def _graded(self, project_id: str) -> Select[GradeRow]:
        shown = select(TraceRow.id).where(is_shown(self._ports.now()))
        return select(GradeRow).where(
            GradeRow.project_id == project_id, GradeRow.trace_id.in_(shown)
        )

"""The themes of failures: what is in them, and what the owner wants to do about each (TRC-7)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import numpy as np
from sqlalchemy import Select, delete, func, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from nx_engine.contracts.traces import InvalidTraceFilterError, TracesError
from nx_engine.modules.traces.failures import Failure, Failures
from nx_engine.modules.traces.forgetting import is_shown
from nx_engine.modules.traces.grouping import split
from nx_engine.modules.traces.models import (
    GradeRow,
    GroupingRow,
    ThemeCaseRow,
    ThemeRow,
    TraceRow,
)
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.theming import ThemeKind, in_themes, store
from nx_engine.modules.traces.vectors import QuestionVectors

LONGEST_NAME = 100
LONGEST_NOTE = 1_000
LEAST_TO_SPLIT = 10
"""Cases of a theme that can have parts (proposed)."""
_EXAMPLES = 3


class ThemePlan(StrEnum):
    """What the owner wants to do about it."""

    DATA = "data"
    """Better answers for training."""
    PROMPT = "prompt"
    """Other words for the agent."""
    IGNORE = "ignore"


class ThemeNotFoundError(TracesError):
    code = "traces.theme_not_found"
    status = 404
    next_step = "Load the page again."


class ThemeNotSplitError(TracesError):
    code = "traces.theme_not_split"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class Theme:
    row: ThemeRow
    size: int
    """Its cases that are still here."""
    examples: Sequence[Failure]
    """Those that stand best for it."""
    to_doubt: int
    """Cases that a grader found bad, and where nobody has said yet that the grader is wrong."""
    parts: Sequence[Theme]

    @property
    def can_split(self) -> bool:
        is_whole = self.row.shape is None and self.row.kind == ThemeKind.MEANING
        return is_whole and self.size >= LEAST_TO_SPLIT


class Themes:
    def __init__(self, ports: Ports, failures: Failures, vectors: QuestionVectors) -> None:
        self._ports = ports
        self._failures = failures
        self._vectors = vectors

    def of(self, grouping_id: str) -> list[Theme]:
        """The largest first, and at the end those that fit nowhere."""
        found = select(ThemeRow).where(ThemeRow.grouping_id == grouping_id)
        with self._ports.read_session() as session:
            of = _by_parent(session.scalars(found).all())
        return self._ordered(of.get(None, ()), of)

    def one(self, theme_id: str) -> Theme:
        with self._ports.read_session() as session:
            row = _get(session, theme_id)
            found = select(ThemeRow).where(ThemeRow.grouping_id == row.grouping_id)
            return self._build(row, _by_parent(session.scalars(found).all()))

    def cases(
        self, theme_id: str, *, cursor: str | None = None, limit: int
    ) -> tuple[list[Failure], str | None]:
        """All of them, the most typical first."""
        after = -1
        if cursor is not None:
            if not (cursor.isascii() and cursor.isdigit()) or len(cursor) > 9:
                raise InvalidTraceFilterError("The next page of the list cannot be found.")
            after = int(cursor)
        with self._ports.read_session() as session:
            _get(session, theme_id)
            found = session.execute(
                self._cases_of(theme_id, ThemeCaseRow.trace_id, ThemeCaseRow.place)
                .where(ThemeCaseRow.place > after)
                .limit(limit + 1)
            ).all()
        more = str(found[limit - 1].place) if len(found) > limit else None
        return self._failures.of([it.trace_id for it in found[:limit]]), more

    def trace_ids(self, theme_id: str, most: int) -> list[str]:
        with self._ports.read_session() as session:
            _get(session, theme_id)
            return list(
                session.scalars(self._cases_of(theme_id, ThemeCaseRow.trace_id).limit(most))
            )

    # What a person changes

    def rename(self, theme_id: str, name: str) -> None:
        """Without a name, it gets the one of the app again."""
        with self._ports.session() as session:
            row = _get(session, theme_id, to_change=True)
            row.name = " ".join(name.split())[:LONGEST_NAME] or None
            self._note("traces.theme_renamed", row, session)

    def plan(self, theme_id: str, plan: ThemePlan | None, note: str = "") -> None:
        with self._ports.session() as session:
            row = _get(session, theme_id, to_change=True)
            row.plan, row.note = plan, note.strip()[:LONGEST_NOTE] or None
            row.planned_by = self._ports.security.identity.current().name
            row.planned_at = self._ports.now()
            self._note(
                "traces.theme_planned", row, session, plan=plan.value if plan is not None else None
            )

    def split(self, theme_id: str) -> None:
        """Finds what is different inside it. All of its cases stay in it too."""
        with self._ports.read_session() as session:
            row = _get(session, theme_id)
            grouping = session.get_one(GroupingRow, row.grouping_id)
            ids = list(session.scalars(self._cases_of(theme_id, ThemeCaseRow.trace_id)))
        if row.shape is not None:
            return
        questions = self._vectors.questions(ids)
        known = self._vectors.read(ids, grouping.model or "")
        questions = {it: questions[it] for it in ids if it in questions and it in known}
        groups = None
        if row.kind == ThemeKind.MEANING and len(questions) >= LEAST_TO_SPLIT:
            groups = split(np.stack([known[it] for it in questions]))
        if groups is None or len(groups.members) < 2:
            raise ThemeNotSplitError(
                "The app finds no clear parts in this theme.",
                next_step="Open its cases, and choose what to do for all of them.",
            )
        with self._ports.session() as session:
            row = _get(session, theme_id, to_change=True)
            if row.shape is not None:
                return
            row.shape = groups.shape.to_bytes()
            store(session, grouping, in_themes(questions, groups, ids), row.id)
            self._note("traces.theme_split", row, session, part_count=len(groups.members))

    def join(self, theme_id: str) -> None:
        """Puts the parts together again. What was planned for them is gone."""
        with self._ports.session() as session:
            row = _get(session, theme_id, to_change=True)
            if row.shape is None:
                return
            parts, new = [], [row.id]
            while new:
                found = select(ThemeRow.id).where(ThemeRow.parent_id.in_(new))
                new = list(session.scalars(found))
                parts += new
            session.execute(delete(ThemeCaseRow).where(ThemeCaseRow.theme_id.in_(parts)))
            session.execute(delete(ThemeRow).where(ThemeRow.id.in_(parts)))
            row.shape = None
            self._note("traces.theme_joined", row, session)

    # Inside

    def _build(self, row: ThemeRow, of: Mapping[str | None, Sequence[ThemeRow]]) -> Theme:
        every = self._cases_of(row.id, ThemeCaseRow.trace_id)
        with self._ports.read_session() as session:
            size = session.scalar(select(func.count()).select_from(every.subquery()))
            first = session.scalars(every.limit(_EXAMPLES)).all()
            graded = select(GradeRow.trace_id).where(
                GradeRow.is_good.is_(False), GradeRow.doubt.is_(None)
            )
            to_doubt = session.scalar(
                select(func.count()).select_from(
                    every.where(ThemeCaseRow.trace_id.in_(graded)).subquery()
                )
            )
        return Theme(
            row=row,
            size=size or 0,
            examples=self._failures.of(first),
            to_doubt=to_doubt or 0,
            parts=self._ordered(of.get(row.id, ()), of),
        )

    def _ordered(
        self, rows: Sequence[ThemeRow], of: Mapping[str | None, Sequence[ThemeRow]]
    ) -> list[Theme]:
        found = [self._build(row, of) for row in rows]
        return sorted(
            found, key=lambda it: (it.row.kind == ThemeKind.OTHER, -it.size, it.row.place)
        )

    def _cases_of(self, theme_id: str, *columns: InstrumentedAttribute[Any]) -> Select[Any]:
        return (
            select(*columns)
            .join(TraceRow, TraceRow.id == ThemeCaseRow.trace_id)
            .where(ThemeCaseRow.theme_id == theme_id, is_shown(self._ports.now()))
            .order_by(ThemeCaseRow.place)
        )

    def _note(self, action: str, row: ThemeRow, session: Session, **details: Any) -> None:
        self._ports.security.audit.record(
            action, "trace_theme", row.id, details, project_id=row.project_id, session=session
        )


def _get(session: Session, theme_id: str, *, to_change: bool = False) -> ThemeRow:
    row = session.get(ThemeRow, theme_id, with_for_update=to_change or None)
    if row is None:
        raise ThemeNotFoundError("This theme is not here any more.")
    return row


def _by_parent(rows: Sequence[ThemeRow]) -> dict[str | None, list[ThemeRow]]:
    found: defaultdict[str | None, list[ThemeRow]] = defaultdict(list)
    for row in rows:
        found[row.parent_id].append(row)
    return found

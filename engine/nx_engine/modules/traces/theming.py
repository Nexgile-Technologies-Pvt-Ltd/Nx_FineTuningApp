"""Groups the failures of a project into themes, in a thread that a job follows (TRC-7)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

import numpy as np
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from nx_engine.contracts.llm import CallRefusedError, CancelToken, LlmCallFailedError
from nx_engine.contracts.traces import AnswerState, TraceFilter, TracesError
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.failures import LEAST, MOST, Failures, is_failure
from nx_engine.modules.traces.filters import filter_from, filter_to
from nx_engine.modules.traces.grouping import Groups, group, names_of
from nx_engine.modules.traces.models import GroupingRow, ThemeCaseRow, ThemeRow, TraceRow
from nx_engine.modules.traces.ports import JOB_GROUP, Ports
from nx_engine.modules.traces.reading import fits
from nx_engine.modules.traces.vectors import QuestionVectors
from nx_engine.modules.traces.work import HowFar, TraceWorkState, Works

_AT_ONCE = 500


class ThemeKind(StrEnum):
    MEANING = "meaning"
    """Its questions mean nearly the same."""
    ERROR = "error"
    """There was no answer, for the same reason."""
    OTHER = "other"
    """They fit nowhere."""


class TooFewFailuresError(TracesError):
    code = "traces.too_few_failures"
    status = 409
    next_step = "Read them in the list, or choose a longer time."


class GroupingFailedError(TracesError):
    code = "traces.grouping_failed"


class GroupingNotFoundError(TracesError):
    code = "traces.grouping_not_found"
    status = 404
    next_step = "Load the page again."


@dataclass(frozen=True, slots=True)
class NewTheme:
    """A theme that is not stored yet."""

    kind: ThemeKind
    trace_ids: Sequence[str]
    words: tuple[str, ...] = ()
    error_code: str | None = None


class Theming:
    def __init__(self, ports: Ports, failures: Failures, vectors: QuestionVectors) -> None:
        self._ports = ports
        self._failures = failures
        self._vectors = vectors
        self._works = Works("traces-themes")

    def start(self, project_id: str, where: TraceFilter) -> GroupingRow:
        """Raises TooFewFailuresError."""
        failures = self._failures.numbers(replace(where, project_id=project_id)).total
        if failures < LEAST:
            count = "is 1 failure" if failures == 1 else f"are {failures} failures"
            raise TooFewFailuresError(f"There {count}. Themes need at least {LEAST}.")
        row = GroupingRow(
            id=new_id(),
            project_id=project_id,
            wanted=filter_to(where),
            state=TraceWorkState.RUNNING,
            done=0,
            total=min(failures, MOST),
            failures=failures,
            made_by=self._ports.security.identity.current().name,
            made_at=self._ports.now(),
        )
        with self._ports.session() as session:
            session.add(row)
            self._ports.security.audit.record(
                "traces.grouping_started",
                "trace_grouping",
                row.id,
                {"failure_count": failures},
                project_id=project_id,
                session=session,
            )
        job_id = self._ports.jobs.submit(
            JOB_GROUP,
            {"work_id": row.id},
            project_id,
            title="Group failures into themes",
            screen_path=f"/traces/themes?project={project_id}&grouping={row.id}",
        )
        with self._ports.session() as session:
            there = session.get_one(GroupingRow, row.id)
            there.job_id = job_id
        return there

    def rows(self, project_id: str) -> Sequence[GroupingRow]:
        """The last 50, the newest first."""
        found = (
            select(GroupingRow)
            .where(GroupingRow.project_id == project_id)
            .order_by(GroupingRow.made_at.desc(), GroupingRow.id.desc())
            .limit(50)
        )
        with self._ports.read_session() as session:
            return session.scalars(found).all()

    def row(self, grouping_id: str) -> GroupingRow:
        with self._ports.read_session() as session:
            row = session.get(GroupingRow, grouping_id)
        if row is None:
            raise GroupingNotFoundError("These themes are not here any more.")
        return row

    def stop(self, grouping_id: str) -> None:
        row = self.row(grouping_id)
        if row.job_id is not None and self._ports.jobs.is_active(row.job_id):
            self._ports.jobs.cancel(row.job_id)

    # The work, in a thread of the engine that the job follows

    def begin(self, grouping_id: str) -> None:
        self._works.begin(grouping_id, self._run)

    def how_far(self, grouping_id: str) -> HowFar:
        is_over = self._works.is_over(grouping_id)
        row = self.row(grouping_id)
        return HowFar(done=row.done, total=row.total, is_over=is_over)

    def halt(self, grouping_id: str) -> None:
        self._works.halt(grouping_id)

    def close(self) -> None:
        self._works.close()

    def end(
        self,
        grouping_id: str,
        state: TraceWorkState,
        problem: str | None = None,
        next_step: str | None = None,
    ) -> Mapping[str, Any]:
        self._works.drop(grouping_id)
        with self._ports.session() as session:
            row = session.get(GroupingRow, grouping_id, with_for_update=True)
            if row is None:
                return {}
            themes = session.scalar(
                select(func.count())
                .select_from(ThemeRow)
                .where(ThemeRow.grouping_id == grouping_id, ThemeRow.kind != ThemeKind.OTHER)
            )
            if row.state == TraceWorkState.RUNNING:
                row.state, row.done_at = state, self._ports.now()
                row.problem, row.next_step = problem, next_step
                self._ports.security.audit.record(
                    "traces.grouping_ended",
                    "trace_grouping",
                    grouping_id,
                    {"state": state.value, "failure_count": row.total, "theme_count": themes},
                    project_id=row.project_id,
                    session=session,
                )
            return {"themes": themes, "failures": row.total}

    def _run(self, grouping_id: str, cancel: CancelToken) -> None:
        row = self.row(grouping_id)
        silent, talks = self._choose(row)
        questions = self._vectors.questions(talks)
        groups: Groups | None = None
        model = None
        if len(questions) >= LEAST and not cancel.cancelled:
            try:
                model = self._vectors.make(
                    row.project_id,
                    questions,
                    job_id=row.job_id,
                    cancel=cancel,
                    done=lambda count: self._note(grouping_id, done=count, total=len(questions)),
                )
            except (CallRefusedError, LlmCallFailedError) as error:
                if cancel.cancelled:
                    return
                raise GroupingFailedError(error.detail, next_step=error.next_step) from None
            known = self._vectors.read(list(questions), model)
            # The order never depends on when a vector was made.
            questions = {it: question for it, question in questions.items() if it in known}
            groups = group(np.stack([known[it] for it in questions]))
        if cancel.cancelled:
            return
        errors = [
            NewTheme(ThemeKind.ERROR, ids, error_code=code or None)
            for code, ids in sorted(silent.items(), key=lambda it: (-len(it[1]), it[0]))
        ]
        themes = [*in_themes(questions, groups, talks), *errors]
        with self._ports.session() as session:
            there = session.get(GroupingRow, grouping_id, with_for_update=True)
            if there is None or there.state != TraceWorkState.RUNNING:
                return
            before = select(ThemeRow.id).where(ThemeRow.grouping_id == grouping_id)
            session.execute(delete(ThemeCaseRow).where(ThemeCaseRow.theme_id.in_(before)))
            session.execute(delete(ThemeRow).where(ThemeRow.grouping_id == grouping_id))
            store(session, there, themes)
            there.model = model
            there.shape = groups.shape.to_bytes() if groups is not None else None
            there.total = there.done = len(talks) + sum(map(len, silent.values()))

    def _choose(self, row: GroupingRow) -> tuple[dict[str, list[str]], list[str]]:
        """The newest failures: those without an answer by their error, and all others."""
        where = filter_from(row.wanted, row.project_id)
        query = (
            select(TraceRow.id, TraceRow.state, TraceRow.error_code)
            .where(*fits(where, self._ports.now()), is_failure())
            .order_by(TraceRow.at.desc(), TraceRow.id.desc())
            .limit(MOST)
        )
        silent: defaultdict[str, list[str]] = defaultdict(list)
        talks = []
        with self._ports.read_session() as session:
            for trace_id, state, error_code in session.execute(query):
                if state == AnswerState.FAILED:
                    silent[error_code or ""].append(trace_id)
                else:
                    talks.append(trace_id)
        return silent, talks

    def _note(self, grouping_id: str, *, done: int, total: int) -> None:
        with self._ports.session() as session:
            if (row := session.get(GroupingRow, grouping_id)) is not None:
                row.done, row.total = done, total


def in_themes(
    questions: Mapping[str, str], groups: Groups | None, everybody: Sequence[str]
) -> list[NewTheme]:
    """The groups as themes, and at the end one with all that fit nowhere, also when it is
    empty: nobody has to guess whether a case is missing."""
    ids = list(questions)
    members = groups.members if groups is not None else ()
    themes = [
        NewTheme(ThemeKind.MEANING, [ids[place] for place in places], words)
        for places, words in zip(members, names_of(list(questions.values()), members), strict=True)
    ]
    grouped = {trace_id for theme in themes for trace_id in theme.trace_ids}
    others = [it for it in everybody if it not in grouped]
    return [*themes, NewTheme(ThemeKind.OTHER, others)]


def store(
    session: Session,
    grouping: GroupingRow,
    themes: Sequence[NewTheme],
    parent_id: str | None = None,
) -> None:
    for place, theme in enumerate(themes):
        row = ThemeRow(
            id=new_id(),
            grouping_id=grouping.id,
            project_id=grouping.project_id,
            parent_id=parent_id,
            kind=theme.kind,
            place=place,
            words=list(theme.words),
            error_code=theme.error_code,
            size=len(theme.trace_ids),
        )
        session.add(row)
        for start in range(0, len(theme.trace_ids), _AT_ONCE):
            ids = theme.trace_ids[start : start + _AT_ONCE]
            # A trace can be deleted while the app works on it.
            here = set(
                session.scalars(select(TraceRow.id).where(TraceRow.id.in_(ids)).with_for_update())
            )
            cases = [
                {
                    "theme_id": row.id,
                    "trace_id": trace_id,
                    "project_id": grouping.project_id,
                    "place": start + number,
                }
                for number, trace_id in enumerate(ids)
                if trace_id in here
            ]
            if cases:
                session.execute(insert(ThemeCaseRow), cases)

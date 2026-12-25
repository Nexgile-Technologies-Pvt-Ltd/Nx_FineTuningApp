"""Reads a finished run case by case, for the screens (EVL-9).

A blind case never appears here: not in a list, not in a filter and not by its ID. The
answers say only how many there are, whatever the filter is.
"""

from __future__ import annotations

import base64
import json
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    ColumnElement,
    and_,
    case,
    exists,
    func,
    literal,
    select,
    tuple_,
)
from sqlalchemy.orm import Session, aliased

from nx_engine.contracts.evaluation import (
    CaseResult,
    EvaluationError,
    RunNotFoundError,
    RunState,
    TestSetKind,
)
from nx_engine.core.types import PageRequest
from nx_engine.modules.evaluation.answers import Answers, AnswerStatus
from nx_engine.modules.evaluation.cases import (
    Case,
    CaseText,
    GraderConfig,
    Importance,
    Passage,
)
from nx_engine.modules.evaluation.deleting import kept
from nx_engine.modules.evaluation.graders import CombinedGrade, GradeStatus
from nx_engine.modules.evaluation.graders.base import shorten
from nx_engine.modules.evaluation.models import CaseRow, RunCaseRow, RunRow
from nx_engine.modules.evaluation.notes import CaseNote, Notes
from nx_engine.modules.evaluation.plan import PLAN, SideName
from nx_engine.modules.evaluation.runner import grade_answer, grader_key
from nx_engine.modules.evaluation.runs import RunNotFinishedError
from nx_engine.modules.evaluation.testsets import (
    SessionFactory,
    TestSets,
    bad_cursor,
)

BATCH = 200
"""So many cases are read at once for an export."""


class CaseView(StrEnum):
    """Which cases of a run to list."""

    ALL = "all"
    NOT_PASSED = "not_passed"
    CRITICAL_NOT_PASSED = "critical_not_passed"
    NO_RESULT = "no_result"
    """An error, an open human label, or a judge that would not decide."""
    BETTER_THAN_FRONTIER = "better_than_frontier"
    WORSE_THAN_FRONTIER = "worse_than_frontier"
    BETTER_THAN_LIVE = "better_than_live"
    WORSE_THAN_LIVE = "worse_than_live"
    BETTER_THAN_BASE = "better_than_base"
    WORSE_THAN_BASE = "worse_than_base"
    GRADERS_DISAGREE = "graders_disagree"


class CaseOrder(StrEnum):
    TEST_SET = "test_set"
    """The order of the cases in the test set."""
    RESULT = "result"
    """Failed first, then those without a result, then passed."""
    IMPORTANCE = "importance"
    """Critical first, then high, normal and low."""
    SLICE = "slice"


class RunCaseNotFoundError(EvaluationError):
    code = "evaluation.run_case_not_found"
    next_step = "Go back to the run and choose a case from its list."


@dataclass(frozen=True, slots=True, kw_only=True)
class RunCaseEntry:
    """One line in the list of the cases of a run."""

    case_id: str
    question: str
    """The start of it."""
    slice: str
    importance: Importance
    critical: bool
    results: Mapping[SideName, GradeStatus]
    """A side that did not take part is missing."""
    disagree: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class RunCasePage:
    items: Sequence[RunCaseEntry]
    next_cursor: str | None
    total: int
    """How many cases fit the filter."""
    hidden_blind_cases: int
    """Blind cases of the run. They are in the totals of the run and in no list."""
    deleted_cases: int
    """Cases whose text was deleted for good after the run. They are in the totals as well."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GivenAnswer:
    """One answer, with what every grader said about it."""

    text: str
    status: AnswerStatus
    problem: str | None
    passages: Sequence[Passage]
    """What a retrieval subject got to read."""
    model_version: str | None
    asked_at: datetime
    result: CombinedGrade


@dataclass(frozen=True, slots=True, kw_only=True)
class SideAnswers:
    side: SideName
    label: str
    status: GradeStatus
    answers: Sequence[GivenAnswer]
    """More than one when each case was asked several times."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunCaseDetail:
    """The question, its source passage and the answers of every side."""

    case: Case
    test_set_kind: TestSetKind
    sides: Sequence[SideAnswers]
    grader_names: Mapping[str, str]
    """By the ID of the grader, which `result.grades` uses."""
    notes: Sequence[CaseNote]


class Reports:
    def __init__(
        self, read: SessionFactory, test_sets: TestSets, answers: Answers, notes: Notes
    ) -> None:
        self._read = read
        self._notes = notes
        self._test_sets = test_sets
        self._answers = answers

    def cases(
        self,
        run_id: str,
        *,
        view: CaseView = CaseView.ALL,
        slice: str | None = None,
        grader: str | None = None,
        order: CaseOrder = CaseOrder.TEST_SET,
        page: PageRequest,
    ) -> RunCasePage:
        """`grader` is the ID of a grader that did not pass the subject's answer."""
        subject, frontier, live, base = RunCaseRow, *(aliased(RunCaseRow) for _ in range(3))
        with self._read() as db:
            row = _finished(db, run_id)
            seen = self._test_sets.visible(db, row.test_set_id)
            query = (
                select(subject, CaseRow, frontier.status, live.status, base.status)
                .join(CaseRow, CaseRow.id == subject.case_id)
                .outerjoin(frontier, _same_case(subject, frontier, SideName.FRONTIER))
                .outerjoin(live, _same_case(subject, live, SideName.LIVE))
                .outerjoin(base, _same_case(subject, base, SideName.BASE))
                .where(subject.run_id == run_id, subject.side == SideName.SUBJECT.value, seen)
            )
            if slice is not None:
                query = query.where(subject.slice == slice)
            if grader is not None:
                is_server = db.get_bind().dialect.name == "postgresql"
                each = func.json_array_elements_text if is_server else func.json_each
                failed_by = each(subject.not_passed_by).table_valued("value")
                query = query.where(
                    exists().select_from(failed_by).where(failed_by.c.value == grader)
                )
            query = query.where(*_wanted(view, subject, frontier, live, base))
            counted = query.with_only_columns(func.count(), maintain_column_froms=True)
            total = db.scalar(counted) or 0
            rank = _rank(order, subject)
            if page.cursor is not None:
                after, position = _read_place(page.cursor)
                query = query.where(tuple_(rank, subject.position) > tuple_(after, position))
            found = db.execute(
                query.add_columns(rank.label("list_rank"))
                .order_by(rank, subject.position)
                .limit(page.limit + 1)
            ).all()
            left_out = (
                select(func.count())
                .select_from(subject)
                .join(CaseRow, CaseRow.id == subject.case_id)
                .where(subject.run_id == run_id, subject.side == SideName.SUBJECT.value, ~seen)
            )
            hidden = db.scalar(left_out.where(kept()))
            deleted = db.scalar(left_out.where(~kept()))
        more = len(found) > page.limit
        found = found[: page.limit]
        return RunCasePage(
            items=[
                RunCaseEntry(
                    case_id=ours.case_id,
                    question=shorten(CaseText.from_json(case.text or "{}").question, 200)
                    if case.text
                    else self._question(case.id),
                    slice=ours.slice,
                    importance=Importance(case.importance),
                    critical=ours.critical,
                    results={
                        name: GradeStatus(status)
                        for name, status in (
                            (SideName.SUBJECT, ours.status),
                            (SideName.FRONTIER, theirs),
                            (SideName.LIVE, now),
                            (SideName.BASE, before),
                        )
                        if status is not None
                    },
                    disagree=ours.disagree,
                )
                for ours, case, theirs, now, before, _ in found
            ],
            next_cursor=_place(found[-1][5], found[-1][0].position) if more else None,
            total=total,
            hidden_blind_cases=hidden or 0,
            deleted_cases=deleted or 0,
        )

    def _question(self, case_id: str) -> str:
        """The question of a blind case that somebody has opened."""
        return shorten(self._test_sets.case(case_id).text.question, 200)

    def case(self, run_id: str, case_id: str) -> RunCaseDetail:
        """Raises CaseHiddenError for a blind case, and CaseDeletedError."""
        with self._read() as db:
            row = _finished(db, run_id)
        [found] = self._details(row, [case_id])
        return found

    def every_case(self, run_id: str) -> Iterator[RunCaseDetail]:
        """The cases that may be shown, in the order of the test set."""
        after = -1
        while True:
            with self._read() as db:
                row = _finished(db, run_id)
                rows = db.execute(
                    select(RunCaseRow.case_id, RunCaseRow.position)
                    .join(CaseRow, CaseRow.id == RunCaseRow.case_id)
                    .where(
                        RunCaseRow.run_id == run_id,
                        RunCaseRow.side == SideName.SUBJECT.value,
                        RunCaseRow.position > after,
                        self._test_sets.visible(db, row.test_set_id),
                    )
                    .order_by(RunCaseRow.position)
                    .limit(BATCH)
                ).all()
            if not rows:
                return
            yield from self._details(row, [case_id for case_id, _ in rows])
            after = rows[-1][1]

    def case_results(self, run_id: str) -> list[CaseResult]:
        """The same cases as `every_case`, without a text."""
        with self._read() as db:
            row = _finished(db, run_id)
            found = db.execute(
                select(CaseRow.key, RunCaseRow.slice, RunCaseRow.status)
                .join(CaseRow, CaseRow.id == RunCaseRow.case_id)
                .where(
                    RunCaseRow.run_id == run_id,
                    RunCaseRow.side == SideName.SUBJECT.value,
                    self._test_sets.visible(db, row.test_set_id),
                )
                .order_by(RunCaseRow.position)
            ).all()
        graded = {GradeStatus.PASSED.value: True, GradeStatus.FAILED.value: False}
        return [
            CaseResult(key=key, slice=part, passed=graded.get(status))
            for key, part, status in found
        ]

    def _details(self, row: RunRow, case_ids: Sequence[str]) -> list[RunCaseDetail]:
        with self._read() as db:
            found = db.scalars(
                select(RunCaseRow).where(
                    RunCaseRow.run_id == row.id, RunCaseRow.case_id.in_(case_ids)
                )
            ).all()
        by_case: defaultdict[str, list[RunCaseRow]] = defaultdict(list)
        for one in found:
            by_case[one.case_id].append(one)
        if missing := [case_id for case_id in case_ids if case_id not in by_case]:
            raise RunCaseNotFoundError(f"This run has no case with the ID {missing[0]}.")
        cases = [self._test_sets.case(case_id) for case_id in case_ids]
        info = self._test_sets.info(row.test_set_id, row.test_set_version)
        answers = self._answers.by_id([a for side in found for a in side.answers])
        grades = self._answers.grades(list(answers), run_id=row.id, until=row.finished_at)
        by_config = {
            (answer_id, config.id): grades[answer_id, key]
            for config in info.graders
            for answer_id in answers
            if (answer_id, key := grader_key(config)) in grades
        }
        labels = {side.name: side.label for side in PLAN.validate_python(row.plan).sides}
        order = list(SideName)
        return [
            RunCaseDetail(
                case=case,
                test_set_kind=info.test_set.kind,
                sides=[
                    SideAnswers(
                        side=SideName(side.side),
                        label=labels[SideName(side.side)],
                        status=GradeStatus(side.status),
                        answers=[
                            GivenAnswer(
                                text=answer.text,
                                status=answer.status,
                                problem=answer.problem,
                                passages=answer.passages,
                                model_version=answer.model_version,
                                asked_at=answer.asked_at,
                                result=grade_answer(
                                    answer, info.graders, by_config, info.grader_rule
                                ),
                            )
                            for answer in (answers[answer_id] for answer_id in side.answers)
                        ],
                    )
                    for side in sorted(
                        by_case[case.id], key=lambda s: order.index(SideName(s.side))
                    )
                ],
                grader_names=names_of(info.graders),
                notes=self._notes.of_case(case),
            )
            for case in cases
        ]


def names_of(graders: Sequence[GraderConfig]) -> dict[str, str]:
    return {grader.id: grader.name or grader.kind for grader in graders}


def _finished(db: Session, run_id: str) -> RunRow:
    row = db.get(RunRow, run_id)
    if row is None:
        raise RunNotFoundError(f"There is no evaluation run with the ID {run_id}.")
    if row.state != RunState.SUCCEEDED.value:
        raise RunNotFinishedError("The cases are shown when the run has finished.")
    return row


def _same_case(
    subject: type[RunCaseRow], other: type[RunCaseRow], side: SideName
) -> ColumnElement[bool]:
    return and_(
        other.run_id == subject.run_id,
        other.case_id == subject.case_id,
        other.side == side.value,
    )


def _wanted(
    view: CaseView,
    subject: type[RunCaseRow],
    frontier: type[RunCaseRow],
    live: type[RunCaseRow],
    base: type[RunCaseRow],
) -> tuple[ColumnElement[bool], ...]:
    passed, failed = GradeStatus.PASSED.value, GradeStatus.FAILED.value
    ours = subject.status
    match view:
        case CaseView.ALL:
            return ()
        case CaseView.NOT_PASSED:
            return (ours != passed,)
        case CaseView.CRITICAL_NOT_PASSED:
            return (ours != passed, subject.critical.is_(True))
        case CaseView.NO_RESULT:
            return (ours.not_in((passed, failed)),)
        case CaseView.BETTER_THAN_FRONTIER:
            return (ours == passed, frontier.status == failed)
        case CaseView.WORSE_THAN_FRONTIER:
            return (ours != passed, frontier.status == passed)
        case CaseView.BETTER_THAN_LIVE:
            return (ours == passed, live.status == failed)
        case CaseView.WORSE_THAN_LIVE:
            return (ours != passed, live.status == passed)
        case CaseView.BETTER_THAN_BASE:
            return (ours == passed, base.status == failed)
        case CaseView.WORSE_THAN_BASE:
            return (ours != passed, base.status == passed)
        case CaseView.GRADERS_DISAGREE:
            return (subject.disagree.is_(True),)


def _rank(order: CaseOrder, subject: type[RunCaseRow]) -> ColumnElement[Any]:
    match order:
        case CaseOrder.TEST_SET:
            return literal(0)
        case CaseOrder.SLICE:
            return func.coalesce(subject.slice, "")
        case CaseOrder.RESULT:
            return case(
                (subject.status == GradeStatus.FAILED.value, 0),
                (subject.status == GradeStatus.PASSED.value, 2),
                else_=1,
            )
        case CaseOrder.IMPORTANCE:
            return case(
                (subject.critical.is_(True), 0),
                (CaseRow.importance == Importance.HIGH.value, 1),
                (CaseRow.importance == Importance.NORMAL.value, 2),
                else_=3,
            )


def _place(rank: int | str, position: int) -> str:
    return base64.urlsafe_b64encode(json.dumps([rank, position]).encode()).decode()


def _read_place(cursor: str) -> tuple[int | str, int]:
    try:
        rank, position = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return (rank if isinstance(rank, str) else int(rank)), int(position)
    except (ValueError, TypeError):
        raise bad_cursor() from None

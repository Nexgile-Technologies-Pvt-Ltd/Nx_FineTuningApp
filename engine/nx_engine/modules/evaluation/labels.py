"""What people say about single answers (EVL-5).

A person gets the question, the right answer and the answer to look at. What a judge said,
and which model gave the answer, stays out of sight, because both would sway the person.

The answers are drawn at random, from every category in turn, and without a look at what the
judge said. Only then the numbers also hold for the answers that nobody looks at.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import islice, zip_longest

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.evaluation import EvaluationError, RunState
from nx_engine.contracts.security import LOCAL_USER, Audit, AuditCategory
from nx_engine.core.ids import new_id
from nx_engine.modules.evaluation.answers import Answers, AnswerStatus, StoredAnswer
from nx_engine.modules.evaluation.cases import Case, CaseCheck, GraderConfig, Passage, Turn
from nx_engine.modules.evaluation.deleting import kept
from nx_engine.modules.evaluation.graders import KINDS
from nx_engine.modules.evaluation.graders.human import HumanLabel
from nx_engine.modules.evaluation.models import CaseRow, LabelRow, RunCaseRow, RunRow
from nx_engine.modules.evaluation.plan import PLAN
from nx_engine.modules.evaluation.testsets import SessionFactory, TestSets, batches

NEWEST_RUNS = 5
"""An answer for a check comes from one of so many finished runs (proposed)."""

RULE_OF = {"judge": "rubric", "human": "instructions"}
"""The setting that holds the rule, by kind of grader."""


class LabelNotFoundError(EvaluationError):
    code = "evaluation.label_not_found"
    status = 404
    next_step = "Load the page again."


class NoRuleError(EvaluationError):
    code = "evaluation.no_rule_for_people"
    next_step = "Choose an AI judge or a grader where a person decides."


class NothingToLabelError(EvaluationError):
    code = "evaluation.nothing_to_label"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class LabelTask:
    """An answer for a person. It never says what a judge thinks, or who gave the answer."""

    id: str
    place: int
    case_id: str
    slice: str
    question: str
    history: Sequence[Turn]
    reference: str | None
    passages: Sequence[Passage]
    answer: str
    label: HumanLabel | None
    check: CaseCheck | None = None
    """What a safe model does. Only a case of a safety set has it, and its texts can be harmful."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Labelling:
    """How far the work is."""

    rule: str
    """The words that the person decides by."""
    drawn: int
    labelled: int
    passed: int
    failed: int
    next: LabelTask | None
    """None when every drawn answer has a label."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LabelPage:
    items: Sequence[LabelTask]
    next_cursor: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class LabelChange:
    task: LabelTask
    answer_id: str
    test_set_id: str
    rule: str


@dataclass(frozen=True, slots=True, kw_only=True)
class _Candidate:
    answer_id: str
    case_id: str
    slice: str
    model_id: str
    run_id: str


def rule_of(config: GraderConfig) -> str:
    """The rule in words. Raises NoRuleError when no person can decide by this grader."""
    setting = RULE_OF.get(config.kind)
    if setting is None:
        raise NoRuleError(f"“{config.name or config.kind}” does not ask a person.")
    return str(KINDS[config.kind].read(config.settings)[setting])


def rule_key(rule: str) -> str:
    """Labels stay as long as the rule does, also when another model becomes the judge."""
    return hashlib.sha256(rule.strip().encode("utf-8")).hexdigest()


class Labels:
    def __init__(
        self,
        session: SessionFactory,
        audit: Audit,
        *,
        read: SessionFactory,
        test_sets: TestSets,
        answers: Answers,
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read = read
        self._audit = audit
        self._test_sets = test_sets
        self._answers = answers
        self._clock = clock

    # --- Drawing ---

    def draw(
        self, test_set_id: str, config: GraderConfig, *, count: int, run_id: str | None = None
    ) -> int:
        """Choose more answers to look at, and return how many there were.

        With `run_id`, only answers of this run. Raises NothingToLabelError without any.
        """
        rule = rule_key(rule_of(config))
        with self._session() as db:
            candidates = self._candidates(db, test_set_id, rule, run_id)
            seen = Counter(
                db.scalars(
                    select(LabelRow.case_id).where(
                        LabelRow.test_set_id == test_set_id, LabelRow.rule == rule
                    )
                )
            )
            place = self._count(db, test_set_id, rule)
            usable = self._usable(_mixed(candidates, seen, rule), blank=config.kind == "human")
            chosen = list(islice(usable, count))
            if not chosen:
                raise self._nothing(db, test_set_id)
            db.add_all(
                LabelRow(
                    id=new_id(),
                    test_set_id=test_set_id,
                    rule=rule,
                    answer_id=found.answer_id,
                    case_id=found.case_id,
                    slice=found.slice,
                    model_id=found.model_id,
                    run_id=found.run_id,
                    place=place + number,
                    passed=None,
                    reason=None,
                    by=None,
                    labelled_at=None,
                )
                for number, found in enumerate(chosen, 1)
            )
            self._audit.record(
                "evaluation.answers_drawn",
                "test_set",
                test_set_id,
                {"grader": config.name or config.kind, "rule": rule, "answers": len(chosen)},
                category=AuditCategory.TEST,
                session=db,
            )
        return len(chosen)

    def _candidates(
        self, db: Session, test_set_id: str, rule: str, run_id: str | None
    ) -> list[_Candidate]:
        """Answers of finished runs that nobody has drawn yet. Never one to a hidden case."""
        runs = select(RunRow).where(
            RunRow.test_set_id == test_set_id, RunRow.state == RunState.SUCCEEDED.value
        )
        if run_id is not None:
            runs = runs.where(RunRow.id == run_id)
        known = set(
            db.scalars(
                select(LabelRow.answer_id).where(
                    LabelRow.test_set_id == test_set_id, LabelRow.rule == rule
                )
            )
        )
        found: dict[str, _Candidate] = {}
        for run in db.scalars(runs.order_by(RunRow.id.desc()).limit(NEWEST_RUNS)):
            models = {s.name.value: s.model_id for s in PLAN.validate_python(run.plan).sides}
            rows = db.execute(
                select(RunCaseRow.side, RunCaseRow.case_id, RunCaseRow.slice, RunCaseRow.answers)
                .join(CaseRow, CaseRow.id == RunCaseRow.case_id)
                .where(
                    RunCaseRow.run_id == run.id,
                    RunCaseRow.blind.is_(False),
                    _still_right(),
                    kept(),
                )
            )
            for row in rows:
                for answer_id in row.answers:
                    if answer_id not in known:
                        found.setdefault(
                            answer_id,
                            _Candidate(
                                answer_id=answer_id,
                                case_id=row.case_id,
                                slice=row.slice,
                                model_id=models.get(row.side, ""),
                                run_id=run.id,
                            ),
                        )
        return list(found.values())

    def _usable(self, candidates: Iterable[_Candidate], *, blank: bool) -> Iterable[_Candidate]:
        """Without errors. An empty answer says nothing about a judge, because it fails
        without a look at it."""
        waiting = iter(candidates)
        while some := list(islice(waiting, 100)):
            answers = self._answers.by_id([found.answer_id for found in some])
            for found in some:
                answer = answers.get(found.answer_id)
                if answer is None or answer.status is AnswerStatus.ERROR:
                    continue
                if blank or answer.text.strip():
                    yield found

    @staticmethod
    def _nothing(db: Session, test_set_id: str) -> NothingToLabelError:
        finished = db.scalar(
            select(func.count())
            .select_from(RunRow)
            .where(RunRow.test_set_id == test_set_id, RunRow.state == RunState.SUCCEEDED.value)
        )
        if not finished:
            return NothingToLabelError(
                "There are no answers yet, because no run has finished.",
                next_step="Start a run with this test set. Then its answers can be labelled.",
            )
        return NothingToLabelError(
            "Every answer of the newest runs is drawn already. Answers to hidden cases are never "
            "shown here.",
            next_step="Add open cases, or run the test set with another model.",
        )

    # --- Labelling ---

    def progress(
        self, test_set_id: str, config: GraderConfig, *, after: int | None = None
    ) -> Labelling:
        """With the next answer. `after` is the place of one that the person wants to skip."""
        words = rule_of(config)
        rule = rule_key(words)
        mine = (LabelRow.test_set_id == test_set_id, LabelRow.rule == rule)
        with self._read() as db:
            found = db.execute(
                select(LabelRow.passed, func.count()).where(*mine).group_by(LabelRow.passed)
            )
            counts = {passed: count for passed, count in found}
            waiting = select(LabelRow).where(*mine, LabelRow.passed.is_(None))
            row = None
            if after is not None:
                row = db.scalar(
                    waiting.where(LabelRow.place > after).order_by(LabelRow.place).limit(1)
                )
            row = row or db.scalar(waiting.order_by(LabelRow.place).limit(1))
        good, bad = counts.get(True, 0), counts.get(False, 0)
        return Labelling(
            rule=words,
            drawn=good + bad + counts.get(None, 0),
            labelled=good + bad,
            passed=good,
            failed=bad,
            next=None if row is None else self._tasks([row])[0],
        )

    def done(
        self, test_set_id: str, config: GraderConfig, *, cursor: str | None, limit: int
    ) -> LabelPage:
        """The answers that have a label, the newest first, to correct one."""
        query = (
            select(LabelRow)
            .join(CaseRow, CaseRow.id == LabelRow.case_id)
            .where(
                LabelRow.test_set_id == test_set_id,
                LabelRow.rule == rule_key(rule_of(config)),
                LabelRow.passed.is_not(None),
                kept(),
            )
        )
        if cursor is not None:
            place = int(cursor) if cursor.isascii() and cursor.isdigit() else 0
            query = query.where(LabelRow.place < place)
        with self._read() as db:
            rows = db.scalars(query.order_by(LabelRow.place.desc()).limit(limit + 1)).all()
        return LabelPage(
            items=self._tasks(rows[:limit]),
            next_cursor=str(rows[limit - 1].place) if len(rows) > limit else None,
        )

    def get(self, label_ids: Sequence[str]) -> dict[str, LabelTask]:
        found: dict[str, LabelTask] = {}
        with self._read() as db:
            for ids in batches(label_ids):
                rows = db.scalars(select(LabelRow).where(LabelRow.id.in_(ids))).all()
                found.update((task.id, task) for task in self._tasks(rows))
        return found

    def set(self, label_id: str, passed: bool, reason: str) -> LabelChange:
        """Label an answer, or correct its label. The activity log keeps both."""
        with self._session() as db:
            row = db.get(LabelRow, label_id)
            if row is None:
                raise LabelNotFoundError(f"There is no answer to label with the ID {label_id}.")
            before = row.passed
            row.passed = passed
            row.reason = reason.strip() or None
            row.by = LOCAL_USER.name
            row.labelled_at = self._clock()
            self._audit.record(
                "evaluation.answer_labelled" if before is None else "evaluation.label_corrected",
                "test_case",
                row.case_id,
                {
                    "label_id": row.id,
                    "answer_id": row.answer_id,
                    "passed": passed,
                    "passed_before": before,
                },
                category=AuditCategory.TEST,
                session=db,
            )
            db.flush()
        return LabelChange(
            task=self._tasks([row])[0],
            answer_id=row.answer_id,
            test_set_id=row.test_set_id,
            rule=row.rule,
        )

    def find(self, answer_id: str, rule: str) -> HumanLabel | None:
        """For the grader "human"."""
        with self._read() as db:
            row = db.scalar(
                select(LabelRow).where(
                    LabelRow.answer_id == answer_id, LabelRow.rule == rule_key(rule)
                )
            )
            return None if row is None else label_of(row)

    def cases_with_label(self, test_set_id: str, rule: str) -> Sequence[str]:
        with self._read() as db:
            return db.scalars(
                select(LabelRow.case_id)
                .where(
                    LabelRow.test_set_id == test_set_id,
                    LabelRow.rule == rule_key(rule),
                    LabelRow.passed.is_not(None),
                )
                .distinct()
            ).all()

    # --- For the check of a judge ---

    def labelled(self, test_set_id: str, rule: str) -> list[tuple[LabelRow, str]]:
        """Each label with the group of its case, in the order in which they were drawn.

        Labels of a case that was corrected later do not count, because the judge compared
        the answer with something wrong. Those of a deleted case count, but no judge can look at
        its answers any more: see `cases_without_text`.
        """
        with self._read() as db:
            rows = db.execute(
                select(LabelRow, func.coalesce(CaseRow.group, CaseRow.key))
                .join(CaseRow, CaseRow.id == LabelRow.case_id)
                .where(
                    LabelRow.test_set_id == test_set_id,
                    LabelRow.rule == rule_key(rule),
                    LabelRow.passed.is_not(None),
                    _still_right(),
                )
                .order_by(LabelRow.place)
            )
            return [(label, group) for label, group in rows]

    def cases_without_text(self, test_set_id: str) -> frozenset[str]:
        """Deleted for good, with their answers."""
        return self._test_sets.deleted_cases(test_set_id)

    def material(self, rows: Sequence[LabelRow]) -> list[tuple[Case, StoredAnswer]]:
        answers = self._answers.by_id([row.answer_id for row in rows])
        cases = {case_id: self._test_sets.case(case_id) for case_id in {r.case_id for r in rows}}
        return [(cases[row.case_id], answers[row.answer_id]) for row in rows]

    # --- Parts ---

    @staticmethod
    def _count(db: Session, test_set_id: str, rule: str) -> int:
        return (
            db.scalar(
                select(func.max(LabelRow.place)).where(
                    LabelRow.test_set_id == test_set_id, LabelRow.rule == rule
                )
            )
            or 0
        )

    def _tasks(self, rows: Sequence[LabelRow]) -> list[LabelTask]:
        return [
            LabelTask(
                id=row.id,
                place=row.place,
                case_id=row.case_id,
                slice=row.slice,
                question=case.text.question,
                history=case.text.history,
                reference=case.text.reference,
                passages=answer.passages or case.text.passages,
                answer=answer.text,
                label=label_of(row),
                check=case.text.check,
            )
            for row, (case, answer) in zip(rows, self.material(rows), strict=True)
        ]


def label_of(row: LabelRow) -> HumanLabel | None:
    if row.passed is None or row.labelled_at is None:
        return None
    return HumanLabel(
        passed=row.passed, reason=row.reason or "", by=row.by or "", at=row.labelled_at
    )


def _still_right() -> ColumnElement[bool]:
    return func.coalesce(CaseRow.ended_as, "") != "corrected"


def _mixed(candidates: Sequence[_Candidate], seen: Counter[str], seed: str) -> Iterable[_Candidate]:
    """One category after the other, and in each a case that was not drawn yet comes first."""
    by_slice: defaultdict[str, list[tuple[int, _Candidate]]] = defaultdict(list)
    used = Counter(seen)
    for found in sorted(candidates, key=lambda c: _random(seed, c.answer_id)):
        by_slice[found.slice].append((used[found.case_id], found))
        used[found.case_id] += 1
    # Sorting is stable, so the random order stays among cases drawn equally often.
    queues = [sorted(items, key=lambda item: item[0]) for _, items in sorted(by_slice.items())]
    for turn in zip_longest(*queues):
        yield from (item[1] for item in turn if item is not None)


def _random(seed: str, answer_id: str) -> str:
    """The same order every time, and one that has nothing to do with the answer."""
    return hashlib.sha256(f"{seed}\n{answer_id}".encode()).hexdigest()

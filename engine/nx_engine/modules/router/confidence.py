"""How well the confidence value of a model tells its wrong answers from its right ones.

A rule for hard cases can send a request on when the model is unsure of its answer. For some
models this value means little. So a person can test it: the model gets the open questions of
the test set of a task, the graders of `evaluation` say which answers are right, and the
screen shows what each limit would have caught.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.evaluation import (
    AnswersNotGradedError,
    AnswerToGrade,
    EvaluationError,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.llm import CallContext
from nx_engine.contracts.router import RouterError, RouterNotFoundError
from nx_engine.contracts.security import THE_APP, Actor, Details
from nx_engine.core.ids import new_id
from nx_engine.core.jobs import Job, JobState
from nx_engine.modules.router.asking import AskedFor, Asking, ModelAnswer
from nx_engine.modules.router.confidence_math import LIMITS, Measured, measure
from nx_engine.modules.router.models import ConfidenceCheckRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policy import RoutingTask
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.targets import Resolved

log = logging.getLogger(__name__)

JOB = "router.check_confidence"

#: More questions make the numbers a little surer, and cost more (proposed).
MOST_QUESTIONS = 200
MOST_TOKENS = 1024
#: The screen offers a test for this many models of a task, the most usual ones.
MODELS_SHOWN = 3

type State = Literal["running", "done", "failed"]
RUNNING: State = "running"
DONE: State = "done"
FAILED: State = "failed"


class CheckNotPossibleError(RouterError):
    code = "router.confidence_check_not_possible"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class Question:
    messages: tuple[dict[str, str], ...]
    reference: str

    @property
    def text(self) -> str:
        return self.messages[-1]["content"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfidenceCheck:
    """One test of one model. It holds numbers, and no question and no answer."""

    id: str
    task: str
    target_id: str
    target_name: str
    test_set_id: str
    test_set_version: int
    job_id: str | None
    state: State
    started_at: datetime
    finished_at: datetime | None
    questions: int
    without_answer: int
    """The model failed, or nobody could say if the answer is right."""
    says_confidence: bool | None
    """None while it runs."""
    measured: Measured | None
    problem: str | None
    next_step: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckedModel:
    target_id: str
    name: str
    problem: str | None
    """Why it cannot be tested now."""
    check: ConfidenceCheck | None
    """The newest one."""


class ConfidenceChecks:
    def __init__(self, parts: Parts, routing: Routing, asking: Asking) -> None:
        self._parts = parts
        self._routing = routing
        self._asking = asking

    # Reading

    def models_of(self, task: RoutingTask) -> list[CheckedModel]:
        """The models that get this task now, and what is known about their value."""
        snapshot = self._routing.without_moves()
        rule = self._routing.policies.active().intact().hard_case_of(task.name)
        limits = (*LIMITS, rule.least_confidence) if rule and rule.least_confidence else LIMITS
        found = []
        for target_id in self._routing.models_of_task(task.name, snapshot)[:MODELS_SHOWN]:
            target = snapshot.book.targets[target_id]
            problem = None
            if task.line_id is None:
                problem = "This task has no tests, so nobody knows which answers are right."
            elif target.refusal is not None:
                problem = target.refusal.reason
            with self._parts.read_session() as session:
                row = session.scalars(
                    select(ConfidenceCheckRow)
                    .where(
                        ConfidenceCheckRow.task == task.name,
                        ConfidenceCheckRow.target_id == target_id,
                    )
                    .order_by(ConfidenceCheckRow.started_at.desc())
                    .limit(1)
                ).first()
            found.append(
                CheckedModel(
                    target_id=target_id,
                    name=target.name,
                    problem=problem,
                    check=_check(row, limits) if row is not None else None,
                )
            )
        return found

    def get(self, check_id: str) -> ConfidenceCheck:
        with self._parts.read_session() as session:
            return _check(_row(session, check_id), LIMITS)

    # Starting

    def start(self, task_name: str, target_id: str) -> ConfidenceCheck:
        """Put the test into the list of jobs. It costs as many answers as it has questions."""
        policy = self._routing.policies.active().intact()
        task = next((t for t in policy.tasks if t.name == task_name), None)
        if task is None:
            raise RouterNotFoundError(f"The active policy has no task “{task_name}”.")
        model = next((m for m in self.models_of(task) if m.target_id == target_id), None)
        if model is None:
            raise RouterNotFoundError(f"This model does not get the task “{task_name}” now.")
        if model.problem is not None or task.line_id is None:
            raise CheckNotPossibleError(
                f"“{model.name}” cannot be tested now. {model.problem}",
                next_step="Look at the task and the model on the router screen.",
            )
        if model.check is not None and model.check.state == RUNNING:
            raise CheckNotPossibleError(
                f"A test of “{model.name}” runs already.", next_step="Wait until it has ended."
            )
        test_set = self._test_set(task, target_id)
        project_id = self._parts.projects.get_line(task.line_id).project_id
        with self._parts.session() as session:
            row = ConfidenceCheckRow(
                id=new_id(),
                task=task.name,
                line_id=task.line_id,
                target_id=target_id,
                target_name=model.name,
                test_set_id=test_set.id,
                test_set_version=test_set.version,
                state=RUNNING,
                started_at=self._parts.clock(),
                questions=0,
                without_answer=0,
            )
            session.add(row)
            session.flush()
            row.job_id = self._parts.submit(
                JOB,
                {"check_id": row.id},
                project_id,
                title=f"Test the confidence value of {model.name}",
                screen_path="/router/hard-cases",
            )
            self._record(session, "router.confidence_check_started", row)
        return _check(row, LIMITS)

    def _test_set(self, task: RoutingTask, target_id: str) -> TestSet:
        """The one that this model has passed for the task, or else the newest one."""
        assert task.line_id is not None
        evaluation = self._parts.evaluation
        target = self._routing.without_moves().book.targets[target_id]
        proof = next((p for p in target.proofs if p.task == task.name), None)
        if proof is not None and proof.evaluation_id is not None:
            try:
                run = evaluation.get_run(proof.evaluation_id)
                return evaluation.get_test_set(run.test_set_id, version=run.test_set_version)
            except EvaluationError:
                log.warning("The test run behind a proof is gone, so the newest test set counts")
        sets = [s for s in evaluation.list_test_sets(task.line_id) if s.kind is TestSetKind.QUALITY]
        if not sets:
            raise CheckNotPossibleError(
                f"The model line of “{task.name}” has no test set.",
                next_step="Write a test set for this model line first.",
            )
        return max(sets, key=lambda s: s.created_at)

    # The steps of the job

    def questions(self, check_id: str) -> list[Question]:
        """The open test cases with a right answer. Blind ones stay blind."""
        with self._parts.read_session() as session:
            row = _row(session, check_id)
        lines = self._parts.evaluation.export_test_set(row.test_set_id, row.test_set_version)
        head, *cases = (json.loads(line) for line in lines)
        usable = [case for case in cases if case.get("reference")]
        # Evenly from the whole set, because cases about one thing often stand together.
        step = max(1.0, len(usable) / MOST_QUESTIONS)
        chosen = [usable[int(n * step)] for n in range(min(len(usable), MOST_QUESTIONS))]
        if not chosen:
            raise CheckNotPossibleError(
                "The test set has no open case with a right answer.",
                next_step="Add cases with a reference answer that are not blind.",
            )
        with self._parts.session() as session:
            _row(session, check_id).questions = len(chosen)
        return [_question(head.get("system_prompt"), case) for case in chosen]

    def ask(self, check_id: str, number: int, messages: Sequence[Mapping[str, str]]) -> ModelAnswer:
        with self._parts.read_session() as session:
            row = _row(session, check_id)
        asked_for = AskedFor(
            job_id=row.job_id or row.id,
            project_id=self._parts.projects.get_line(row.line_id).project_id,
            line_id=row.line_id,
        )
        return self._asking.ask(
            self._model(row),
            messages,
            key=f"router:{row.id}:{number}",
            asked_for=asked_for,
            max_tokens=MOST_TOKENS,
        )

    def _model(self, row: ConfidenceCheckRow) -> Resolved:
        """Asked again for each question, so that a licence that was taken away counts."""
        found = self._routing.named_now(row.target_id)
        if found is None:
            raise CheckNotPossibleError(
                f"“{row.target_name}” does not run any more, or no rule names it.",
                next_step="Start the test again for the model that answers now.",
            )
        return found

    def finish(
        self, check_id: str, answered: Sequence[tuple[AnswerToGrade, float]], unanswered: int
    ) -> None:
        """Let the graders say which answers are right, and store the numbers."""
        with self._parts.read_session() as session:
            row = _row(session, check_id)
        if not answered:
            self._store(check_id, unanswered=unanswered, says_confidence=False)
            return
        context = CallContext(
            project_id=self._parts.projects.get_line(row.line_id).project_id,
            line_id=row.line_id,
            job_id=row.job_id,
        )
        try:
            grades = self._parts.evaluation.grade_answers(
                row.test_set_id,
                [answer for answer, _ in answered],
                version=row.test_set_version,
                context=context,
            )
        except (AnswersNotGradedError, EvaluationError) as error:
            self.fail(check_id, error.detail, error.next_step)
            return
        pairs = [
            (round(confidence, 4), grade.passed)
            for (_, confidence), grade in zip(answered, grades, strict=True)
            if grade.passed is not None
        ]
        self._store(
            check_id,
            unanswered=unanswered + len(answered) - len(pairs),
            says_confidence=True,
            pairs=pairs,
        )

    def _store(
        self,
        check_id: str,
        *,
        unanswered: int,
        says_confidence: bool,
        pairs: Sequence[tuple[float, bool]] = (),
    ) -> None:
        with self._parts.session() as session:
            row = _row(session, check_id)
            row.state, row.finished_at = DONE, self._parts.clock()
            row.without_answer, row.says_confidence = unanswered, says_confidence
            # In the order of their size, so that no value belongs to a certain question.
            row.answers = json.dumps(sorted(pairs))
            self._record(session, "router.confidence_checked", row, actor=THE_APP)

    def fail(self, check_id: str, problem: str, next_step: str | None) -> None:
        with self._parts.session() as session:
            row = _row(session, check_id)
            if row.state != RUNNING:
                return
            row.state, row.finished_at = FAILED, self._parts.clock()
            row.problem, row.next_step = problem, next_step
            self._record(session, "router.confidence_check_failed", row, actor=THE_APP)

    def job_ended(self, job: Job) -> None:
        """The job was cancelled, or it broke. After a good end there is nothing to do."""
        words = "Somebody stopped the test."
        if job.state is not JobState.CANCELLED:
            words = job.reason or "The test ended early."
        self.fail(str(job.payload["check_id"]), words, job.next_step or "Start the test again.")

    def _record(
        self,
        session: Session,
        action: str,
        row: ConfidenceCheckRow,
        *,
        actor: Actor | None = None,
    ) -> None:
        details: Details = {
            "task": row.task,
            "model_name": row.target_name,
            "test_set_id": row.test_set_id,
            "test_set_version": row.test_set_version,
            "questions": row.questions,
        }
        self._parts.security.audit.record(
            action,
            "confidence_check",
            row.id,
            details,
            actor=actor,
            project_id=self._parts.projects.get_line(row.line_id).project_id,
            session=session,
        )


def _row(session: Session, check_id: str) -> ConfidenceCheckRow:
    row = session.get(ConfidenceCheckRow, check_id)
    if row is None:
        raise RouterNotFoundError("This test is not there any more.")
    return row


def _question(prompt: str | None, case: Mapping[str, Any]) -> Question:
    """What the model gets in a test run of `evaluation`: the instruction, the conversation
    before, and the question."""
    messages = [{"role": "system", "content": prompt}] if prompt else []
    for turn in case.get("history") or ():
        messages.append({"role": str(turn["role"]), "content": str(turn["content"])})
    messages.append({"role": "user", "content": str(case["question"])})
    return Question(messages=tuple(messages), reference=str(case["reference"]))


def _check(row: ConfidenceCheckRow, limits: Sequence[float]) -> ConfidenceCheck:
    pairs = json.loads(row.answers) if row.answers else []
    check = ConfidenceCheck(
        id=row.id,
        task=row.task,
        target_id=row.target_id,
        target_name=row.target_name,
        test_set_id=row.test_set_id,
        test_set_version=row.test_set_version,
        job_id=row.job_id,
        state=cast(State, row.state),
        started_at=row.started_at,
        finished_at=row.finished_at,
        questions=row.questions,
        without_answer=row.without_answer,
        says_confidence=row.says_confidence,
        measured=None,
        problem=row.problem,
        next_step=row.next_step,
    )
    return replace(check, measured=measure(pairs, limits=limits)) if pairs else check

"""Takes each distillation from one step to the next.

A distillation is not one job, because a job may not wait for another one. Its state is in the
table, and every step starts something that ends by itself: a test run, a job, a training run.
When it ends, an event arrives here and `advance` looks at the row again. So nothing is lost when
the app stops: `start` calls `advance` for every distillation that has not ended.

`advance` can be called at any time and more than once. It only does what is still missing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from threading import RLock
from typing import TYPE_CHECKING, Any

from nx_engine.contracts.catalogue import Catalogue, CatalogueError, ModelKind
from nx_engine.contracts.distill import (
    DistillError,
    DistilState,
    DistilStep,
    DistilTestOutcome,
    load_distil_file,
)
from nx_engine.contracts.evaluation import (
    RUN_FINISHED_TOPIC,
    Assessment,
    Evaluation,
    EvaluationError,
    EvaluationRun,
    RunNotFoundError,
    RunState,
    Subject,
)
from nx_engine.contracts.fit import Fit, Verdict
from nx_engine.contracts.projects import Outcome
from nx_engine.core import events, registry
from nx_engine.core.types import utc_now

from .gap import DistilTestResult, Side, decide
from .models import RunRow
from .plan import about_the_judge

if TYPE_CHECKING:
    from .service import DistillService


class Flow:
    def __init__(self, service: DistillService) -> None:
        self._service = service
        self._one_at_a_time = RLock()
        """Two events can arrive for the same run at once, such as the ends of its two tests."""
        self._stop_listening: Callable[[], None] = lambda: None

    def start(self) -> None:
        self._stop_listening = events.subscribe(RUN_FINISHED_TOPIC, self._a_test_has_ended)
        for row in self._service.unfinished():
            self.advance(row.id)

    def stop(self) -> None:
        self._stop_listening()

    def _a_test_has_ended(self, group: Sequence[events.Event]) -> None:
        ended = {event.data.get("run_id") for event in group}
        for row in self._service.unfinished():
            if row.teacher_test_id in ended or row.student_test_id in ended:
                self.advance(row.id)

    def advance(self, run_id: str) -> None:
        with self._one_at_a_time:
            row = self._service.row(run_id)
            if DistilState(row.state).is_final or row.state == DistilState.PAUSED:
                return
            if row.step == DistilStep.TEST:
                self._test(row)

    # --- the test of teacher and student ----------------------------------------

    def _test(self, row: RunRow) -> None:
        evaluation = registry.get(Evaluation)
        try:
            if row.teacher_test_id is None or row.student_test_id is None:
                row = self._begin_the_tests(evaluation, row)
            assert row.teacher_test_id is not None
            assert row.student_test_id is not None
            teacher = evaluation.get_run(row.teacher_test_id)
            student = evaluation.get_run(row.student_test_id)
        except (EvaluationError, CatalogueError) as error:
            self._the_test_failed(row, error.detail, error.next_step)
            return
        for name, run in ((row.teacher_name, teacher), (row.student_name, student)):
            if run.state in (RunState.FAILED, RunState.CANCELLED):
                self._the_test_failed(
                    row,
                    f"The test of {name} did not finish. {run.failure_reason or ''}".strip(),
                    "Open the test run under Evaluation and look at the reason. Then test again.",
                )
                return
        if teacher.state is RunState.SUCCEEDED and student.state is RunState.SUCCEEDED:
            self._decide(row, self.result(row, teacher, student))

    def _begin_the_tests(self, evaluation: Evaluation, row: RunRow) -> RunRow:
        """Both answer the same version of the same test set. Its blind cases stay closed, because
        they are for the student that comes out at the end."""
        assert row.test_set_id is not None
        version = evaluation.get_test_set(row.test_set_id).version
        kind = registry.get(Catalogue).get_model(row.teacher_id).kind
        if kind is ModelKind.HOSTED:
            teacher = Subject.hosted_model(row.teacher_id, label=row.teacher_name)
        elif kind is ModelKind.TUNED:
            teacher = Subject.version(row.teacher_id, label=row.teacher_name)
        else:
            teacher = Subject.stock_model(row.teacher_id, label=row.teacher_name)
        student = Subject.stock_model(row.student_id, label=row.student_name)
        ids = {
            who: evaluation.run(
                row.test_set_id,
                subject,
                test_set_version=version,
                trigger=f"Distillation “{row.name}”"[:200],
                idempotency_key=f"distill:{row.id}:{row.test_attempt}:{who}",
            ).id
            for who, subject in (("teacher", teacher), ("student", student))
        }
        self._service.change(
            row.id,
            state=DistilState.RUNNING,
            started_at=row.started_at or utc_now(),
            test_set_version=version,
            teacher_test_id=ids["teacher"],
            student_test_id=ids["student"],
        )
        return self._service.row(row.id)

    def result(
        self, row: RunRow, teacher: EvaluationRun, student: EvaluationRun
    ) -> DistilTestResult:
        evaluation = registry.get(Evaluation)
        compared = evaluation.compare_runs(teacher.id, student.id)
        return decide(
            Side(name=row.teacher_name, run=teacher, assessment=_assessment(evaluation, teacher)),
            Side(name=row.student_name, run=student, assessment=_assessment(evaluation, student)),
            minimum_points=load_distil_file(row.run_file).distillation.minimum_gap,
            prompt_categories=self._service.prompts.categories(row.prompt_set_id),
            compared=compared.overall,
            compared_slices=compared.slices,
            notes=about_the_judge(
                evaluation.get_test_set(teacher.test_set_id), row.teacher_id, row.teacher_name
            ),
        )

    def _the_test_failed(self, row: RunRow, reason: str, next_step: str) -> None:
        self._service.change(
            row.id,
            action="distill.run_paused",
            state=DistilState.PAUSED,
            code="test_failed",
            reason=reason,
            next_step=next_step,
        )
        self._service.log(row.line_id, row.id, Outcome.INFO, "The distillation waits.", reason)

    def _decide(self, row: RunRow, result: DistilTestResult) -> None:
        saved: dict[str, Any] = {"test_result": result.model_dump(mode="json")}
        if result.outcome is DistilTestOutcome.PASSED:
            self._service.decisions.no_longer_needed(row)
            self.ask_the_teacher(row, "distill.test_passed", **saved)
            return
        self._service.change(row.id, **saved)
        if (who := self._who_overruled(row, result.outcome)) is not None:
            self.ask_the_teacher(row, "distill.test_overruled", override_id=who)
            return
        refused = result.outcome is DistilTestOutcome.TEACHER_FAILS
        self._service.change(
            row.id,
            action="distill.run_failed" if refused else "distill.run_paused",
            state=DistilState.FAILED if refused else DistilState.PAUSED,
            code=result.outcome.value,
            reason=result.headline,
            next_step=result.next_step,
            ended_at=utc_now() if refused else None,
        )
        self._service.log(
            row.line_id,
            row.id,
            Outcome.FAILED if refused else Outcome.INFO,
            "The distillation ended after its test."
            if refused
            else "The distillation waits after its test.",
            f"{result.headline} {result.detail}",
        )

    def _who_overruled(self, row: RunRow, outcome: DistilTestOutcome) -> str | None:
        """The ID of a decision that counts now against this outcome, here or in the fit check."""
        if not outcome.can_be_overruled:
            return None
        mine = self._service.decisions.active(row.line_id, row.teacher_id, row.student_id)
        if mine is not None and mine.overrules is outcome:
            return mine.id
        if outcome is DistilTestOutcome.STUDENT_GOOD_ENOUGH:
            theirs = registry.get(Fit).active_override(row.line_id)
            if theirs is not None and theirs.overrules is Verdict.USE_SMALLER_MODEL:
                return theirs.id
        return None

    # --- the answers of the teacher -----------------------------------------------

    def ask_the_teacher(self, row: RunRow, action: str, **values: Any) -> None:
        """Go to the step that costs money. Only a passed test or a decision comes here."""
        self._service.change(
            row.id,
            action=action,
            state=DistilState.QUEUED,
            step=DistilStep.ANSWERS,
            code=None,
            reason=None,
            next_step=None,
            **values,
        )
        self.advance(row.id)


def _assessment(evaluation: Evaluation, run: EvaluationRun) -> Assessment | None:
    try:
        return evaluation.assess(run.id)
    except EvaluationError:  # Its rules cannot be read now. `gap` has the ones of a new line.
        return None


def tests_of(row: RunRow) -> tuple[EvaluationRun | None, EvaluationRun | None]:
    """The two test runs as they are now. None when a run was not started or is gone."""
    evaluation = registry.get(Evaluation)

    def find(run_id: str | None) -> EvaluationRun | None:
        try:
            return None if run_id is None else evaluation.get_run(run_id)
        except RunNotFoundError:
            return None

    return find(row.teacher_test_id), find(row.student_test_id)


def must_wait_for_a_decision(row: RunRow) -> DistilTestResult | None:
    """The result that somebody can answer now. Raises when the run does not wait for that."""
    if row.state != DistilState.PAUSED or row.step != DistilStep.TEST:
        raise DistillError(
            "This distillation does not wait for a decision about its test.",
            code="distill.run_state",
            status=409,
            next_step="Load the distillation again and look at its step.",
        )
    return None if row.test_result is None else DistilTestResult.model_validate(row.test_result)

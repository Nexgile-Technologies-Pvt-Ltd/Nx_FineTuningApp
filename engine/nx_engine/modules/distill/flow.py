"""Takes each distillation from one step to the next.

A distillation is not one job, because a job may not wait for another one. Its state is in the
table, and every step starts something that ends by itself: a test run, a job, a training run.
When it ends, an event arrives here and `advance` looks at the row again. So nothing is lost when
the app stops: `start` calls `advance` for every distillation that has not ended.

`advance` can be called at any time and more than once. It only does what is still missing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from threading import RLock
from typing import TYPE_CHECKING, Any

from nx_engine.contracts.catalogue import Catalogue, CatalogueError, ModelKind, Purpose
from nx_engine.contracts.datasets import TOPIC_RUN_ENDED, Datasets, DatasetsError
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
from nx_engine.contracts.registry import (
    TOPIC_GATE_DECIDED,
    TOPIC_VERSION_REGISTERED,
    GateEvidence,
    GateKind,
    GateOpenError,
    GateRequest,
    Gates,
    GateState,
    GateSubject,
)
from nx_engine.contracts.training import RUN_FINISHED as TRAINING_FINISHED
from nx_engine.contracts.training import DatasetRef, RunSpec, Training
from nx_engine.contracts.training import Run as TrainingRun
from nx_engine.contracts.training import RunState as TrainingState
from nx_engine.core import db, events, jobs, registry
from nx_engine.core.types import utc_now

from .comparison import GENERAL_TEST_FAILED, TEST_FAILED
from .dataset import CHECK_STOPPED
from .gap import DistilTestResult, Side, decide
from .models import RunRow
from .plan import about_the_judge, problem_of
from .several import TeacherOfRun, as_one, changed, key_of, teachers_of, working
from .teacher import Stopped
from .work import ANSWER, DATASET

if TYPE_CHECKING:
    from .service import DistillService


PAUSED = "paused"
"""A person paused the job. It is still there, and goes on from where it was."""


class Flow:
    def __init__(self, service: DistillService) -> None:
        self._service = service
        self._one_at_a_time = RLock()
        """Two events can arrive for the same run at once, such as the ends of its two tests."""
        self._stop_listening: Callable[[], None] = lambda: None

    def start(self) -> None:
        self._stop_listening = events.subscribe(
            [
                RUN_FINISHED_TOPIC,
                TOPIC_RUN_ENDED,
                TOPIC_GATE_DECIDED,
                TRAINING_FINISHED,
                TOPIC_VERSION_REGISTERED,
                "jobs.changed",
            ],
            self._something_has_ended,
        )
        for row in self._service.unfinished():
            self.advance(row.id)

    def stop(self) -> None:
        self._stop_listening()

    def _something_has_ended(self, group: Sequence[events.Event]) -> None:
        """The runs that wait for one of these events look at their step again."""
        for event in group:
            if event.topic == "jobs.changed" and event.data.get("kind") not in (ANSWER, DATASET):
                continue
            about = {event.data.get(name) for name in ("run_id", "version_id", "gate_id", "id")} - {
                None
            }
            for row in self._service.unfinished():
                if event.topic == "jobs.changed":
                    if row.job_id in about:
                        self._follow_the_job(row, str(event.data.get("state")))
                elif event.topic == TOPIC_GATE_DECIDED:
                    if row.gate_id in about:
                        self._after_the_decision(row, str(event.data.get("state")))
                elif event.topic == TOPIC_VERSION_REGISTERED:
                    if row.step == DistilStep.REPORT and event.data.get("line_id") == row.line_id:
                        self.advance(row.id)
                elif about & {
                    *(one.test_id for one in teachers_of(row)),
                    *(one.dataset_version_id for one in teachers_of(row)),
                    row.student_test_id,
                    row.dataset_version_id,
                    row.training_run_id,
                    row.final_test_id,
                    row.ordinary_run_id,
                    row.ordinary_test_id,
                    row.general_test_id,
                }:
                    self.advance(row.id)

    def advance(self, run_id: str) -> None:
        with self._one_at_a_time:
            row = self._service.row(run_id)
            if DistilState(row.state).is_final or row.state == DistilState.PAUSED:
                return
            match DistilStep(row.step):
                case DistilStep.TEST:
                    self._test(row)
                case DistilStep.ANSWERS:
                    self._answers(row)
                case DistilStep.DATASET:
                    self._dataset(row)
                case DistilStep.TRAINING:
                    self._training(row)
                case DistilStep.REPORT:
                    self._report(row)

    def wait_for_a_person(self, row: RunRow, why: Stopped, **values: Any) -> None:
        self._service.change(
            row.id,
            action="distill.run_paused",
            state=DistilState.PAUSED,
            **{**why.as_data(), "job_id": None, **values},
        )
        self._service.log(row.line_id, row.id, Outcome.INFO, "The distillation waits.", why.reason)

    def go_on(self, run_id: str) -> None:
        """Try the step again that waits, after a person has done something about it."""
        row = self._service.row(run_id)
        if row.state != DistilState.PAUSED:
            return
        if row.code == PAUSED and row.job_id is not None:
            jobs.resume(row.job_id)
            self._service.change(run_id, state=DistilState.RUNNING, **_NO_REASON)
            return
        self._service.change(
            run_id,
            action="distill.run_resumed",
            state=DistilState.QUEUED,
            gate_id=None,
            **_NO_REASON,
            **_start_again(row),
        )
        with self._one_at_a_time:
            if row.code == CHECK_STOPPED:
                self._submit(self._service.row(run_id), DATASET, check_again=True)
            else:
                self.advance(run_id)

    # --- the test of teacher and student ----------------------------------------

    def _test(self, row: RunRow) -> None:
        evaluation = registry.get(Evaluation)
        try:
            if row.teacher_test_id is None or row.student_test_id is None:
                row = self._begin_the_tests(evaluation, row)
            assert row.student_test_id is not None
            teachers = {
                one.id: evaluation.get_run(one.test_id)
                for one in working(row)
                if one.test_id is not None
            }
            student = evaluation.get_run(row.student_test_id)
        except (EvaluationError, CatalogueError) as error:
            self._the_test_failed(row, error.detail, error.next_step)
            return
        names = {one.id: one.name for one in teachers_of(row)}
        tested = [(names[model_id], run) for model_id, run in teachers.items()]
        for name, run in (*tested, (row.student_name, student)):
            if run.state in (RunState.FAILED, RunState.CANCELLED):
                self._the_test_failed(
                    row,
                    f"The test of {name} did not finish. {run.failure_reason or ''}".strip(),
                    "Open the test run under Evaluation and look at the reason. Then test again.",
                )
                return
        if all(run.state is RunState.SUCCEEDED for run in (*teachers.values(), student)):
            self._decide(row, self.result(row, teachers, student))

    def _begin_the_tests(self, evaluation: Evaluation, row: RunRow) -> RunRow:
        """All answer the same version of the same test set. Its blind cases stay closed, because
        they are for the student that comes out at the end."""
        assert row.test_set_id is not None
        version = evaluation.get_test_set(row.test_set_id).version
        subjects = {"student": Subject.stock_model(row.student_id, label=row.student_name)}
        teachers = working(row)
        for one in teachers:
            who = "teacher" if one is teachers[0] else f"teacher:{one.id}"
            subjects[who] = _as_subject(one)
        ids = {
            who: evaluation.run(
                row.test_set_id,
                subject,
                test_set_version=version,
                trigger=f"Distillation “{row.name}”"[:200],
                idempotency_key=f"distill:{row.id}:{row.test_attempt}:{who}",
            ).id
            for who, subject in reversed(subjects.items())
        }
        tests = {
            one.id: {"test_id": ids["teacher" if one is teachers[0] else f"teacher:{one.id}"]}
            for one in teachers
        }
        self._service.change(
            row.id,
            state=DistilState.RUNNING,
            started_at=row.started_at or utc_now(),
            test_set_version=version,
            teacher_test_id=ids["teacher"],
            student_test_id=ids["student"],
            **changed(row, tests),
        )
        return self._service.row(row.id)

    def result(
        self, row: RunRow, tests: Mapping[str, EvaluationRun], student: EvaluationRun
    ) -> DistilTestResult:
        """`tests` has the one of each teacher, by the ID of its model."""
        evaluation = registry.get(Evaluation)
        choice = load_distil_file(row.run_file).distillation
        first, teachers = next(iter(tests.values())), working(row)
        test_set = evaluation.get_test_set(first.test_set_id)
        rules = _assessment(evaluation, first)
        if row.teachers:
            one = as_one(teachers, choice, tests, student, evaluation.compare_runs)
            teacher, compared, teacher_of = one.teacher, one.compared, one.teacher_of
            measured = one.student
        else:
            teacher, measured, teacher_of = first, student, {}
            compared = evaluation.compare_runs(first.id, student.id)
        return decide(
            Side(name=row.teacher_name, run=teacher, assessment=rules, count=len(teachers)),
            Side(name=row.student_name, run=measured, assessment=_assessment(evaluation, student)),
            minimum_points=choice.minimum_gap,
            prompt_categories=self._service.prompts.categories(row.prompt_set_id),
            compared=compared.overall,
            compared_slices=compared.slices,
            teacher_of=teacher_of,
            notes=[
                note for one in teachers for note in about_the_judge(test_set, one.id, one.name)
            ],
        )

    def _the_test_failed(self, row: RunRow, reason: str, next_step: str) -> None:
        self.wait_for_a_person(row, Stopped(code="test_failed", reason=reason, next_step=next_step))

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
        mine = self._service.decisions.active(row.line_id, key_of(row), row.student_id)
        if mine is not None and mine.overrules is outcome:
            return mine.id
        if outcome is DistilTestOutcome.STUDENT_GOOD_ENOUGH:
            theirs = registry.get(Fit).active_override(row.line_id)
            if theirs is not None and theirs.overrules is Verdict.USE_SMALLER_MODEL:
                return theirs.id
        return None

    # --- the answers of the teacher -----------------------------------------------

    def ask_the_teacher(self, row: RunRow, action: str, **values: Any) -> None:
        """Go to the step that costs money. Only a passed test or a decision comes here. When the
        teacher only scores the answers of the student, it writes none before the training."""
        self._service.change(
            row.id,
            action=action,
            state=DistilState.QUEUED,
            step=DistilStep.DATASET if row.is_on_policy else DistilStep.ANSWERS,
            **_NO_REASON,
            **values,
        )
        self.advance(row.id)

    def _answers(self, row: RunRow) -> None:
        if self._is_worked_on(row):
            return
        try:
            registry.get(Gates).require(may_teach(row))
        except GateOpenError as gate:
            self._wait_for_the_gate(row, gate)
            return
        self._submit(row, ANSWER)

    def _dataset(self, row: RunRow) -> None:
        """The check of `datasets` runs by itself, and says when it has ended."""
        if self._is_worked_on(row):
            return
        if row.is_on_policy:
            try:
                registry.get(Gates).require(may_teach(row))
            except GateOpenError as gate:
                self._wait_for_the_gate(row, gate)
                return
        elif row.rows_added is not None and row.dataset_version_id is not None:
            try:
                if registry.get(Datasets).support_result(row.dataset_version_id).is_running:
                    return
            except DatasetsError:
                pass  # The version is gone, and the job makes a new one.
        self._submit(row, DATASET)

    def make_the_dataset(self, row: RunRow, action: str | None = None) -> None:
        self._service.change(
            row.id,
            action=action,
            state=DistilState.QUEUED,
            step=DistilStep.DATASET,
            job_id=None,
            **_NO_REASON,
        )
        self.advance(row.id)

    # --- the training -------------------------------------------------------------------

    def _training(self, row: RunRow) -> None:
        """The normal trainer, with the normal run file. There is no second way."""
        training = registry.get(Training)
        try:
            if row.training_run_id is None:
                run = self._started_before(training, row) or training.launch(
                    self.training_spec(row), project_id=row.project_id, line_id=row.line_id
                )
                self._service.change(
                    row.id, state=DistilState.RUNNING, training_run_id=run.id, gate_id=None
                )
            else:
                run = training.get_run(row.training_run_id)
        except GateOpenError as gate:
            self._wait_for_the_gate(row, gate)
            return
        except Exception as error:
            problem = problem_of(error)
            if problem is None:
                raise
            self.wait_for_a_person(
                row,
                Stopped(code=problem.code, reason=problem.detail, next_step=problem.next_step),
            )
            return
        if run.state is TrainingState.SUCCEEDED:
            self._service.change(
                row.id,
                action="distill.student_trained",
                state=DistilState.QUEUED,
                step=DistilStep.REPORT,
            )
            self.advance(row.id)
        elif run.state in (TrainingState.FAILED, TrainingState.CANCELLED):
            how = "was cancelled" if run.state is TrainingState.CANCELLED else "failed"
            self.wait_for_a_person(
                row,
                Stopped(
                    code="training_ended",
                    reason=f"The training {how}. {run.reason or ''}".strip(),
                    next_step="Go on to train again on the same dataset. "
                    f"{run.next_step or ''}".strip(),
                ),
            )

    def training_spec(self, row: RunRow) -> RunSpec:
        assert row.dataset_version_id is not None
        spec = load_distil_file(row.run_file)
        if row.is_on_policy and row.teachers:
            return spec.with_questions(
                {
                    one.id: _reference(one.dataset_version_id)
                    for one in working(row)
                    if one.dataset_version_id is not None
                }
            )
        return spec.with_dataset(_reference(row.dataset_version_id))

    @staticmethod
    def _started_before(training: Training, row: RunRow) -> TrainingRun | None:
        """The app can stop between the start of the training and the note about it."""
        for run in training.list_runs(row.line_id):
            if run.spec.stages[0].dataset.version_id == row.dataset_version_id:
                ended = run.state in (TrainingState.FAILED, TrainingState.CANCELLED)
                return None if ended else run
        return None

    # --- the comparison ------------------------------------------------------------------

    def _report(self, row: RunRow) -> None:
        try:
            why = self._service.comparison.advance(row)
        except GateOpenError as gate:
            self._wait_for_the_gate(row, gate)
            return
        if why is not None:
            self.wait_for_a_person(row, why)

    def without_the_ordinary_one(self, row: RunRow, reason: str) -> None:
        """The report is made from the other three."""
        self._service.comparison.do_without(row, reason)
        self._service.change(row.id, state=DistilState.QUEUED, gate_id=None, **_NO_REASON)
        self.advance(row.id)

    # --- jobs and gates --------------------------------------------------------------------

    def _submit(self, row: RunRow, kind: str, *, check_again: bool = False) -> None:
        titles = {
            ANSWER: f"Answers of {row.teacher_name} for “{row.name}”",
            DATASET: f"Dataset for “{row.name}”",
        }
        with db.session():
            job_id = jobs.submit(
                kind,
                {"run_id": row.id, "check_again": check_again},
                row.project_id,
                title=titles[kind][:200],
                screen_path=f"/distill/runs/{row.id}",
            )
            self._service.change(row.id, state=DistilState.RUNNING, job_id=job_id)

    def _is_worked_on(self, row: RunRow) -> bool:
        """Also takes the result of a job whose end was missed."""
        if row.job_id is None:
            return False
        try:
            job = jobs.get(row.job_id)
        except jobs.JobNotFoundError:
            return False
        if job.state in jobs.FINAL:
            self.a_job_has_ended(job)
        return True

    def _follow_the_job(self, row: RunRow, state: str) -> None:
        """Somebody can pause a job in the list of all jobs too."""
        if state == jobs.JobState.PAUSED and row.state == DistilState.RUNNING:
            self._service.change(
                row.id,
                action="distill.run_paused",
                state=DistilState.PAUSED,
                code=PAUSED,
                reason="Somebody paused it.",
                next_step="Go on when you are ready. Nothing that was paid for is lost.",
            )
        elif state in (jobs.JobState.QUEUED, jobs.JobState.RUNNING) and row.code == PAUSED:
            self._service.change(row.id, state=DistilState.RUNNING, **_NO_REASON)

    def a_job_has_ended(self, job: jobs.Job) -> None:
        """Called in the engine, in the same transaction that ends the job."""
        row = self._service.find(str(job.payload.get("run_id")))
        if row is None or row.job_id != job.id or DistilState(row.state).is_final:
            return
        if job.state is not jobs.JobState.SUCCEEDED:
            cancelled = job.state is jobs.JobState.CANCELLED
            self.wait_for_a_person(
                row,
                Stopped(
                    code="job_ended",
                    reason="Somebody cancelled this work in the list of jobs."
                    if cancelled
                    else job.reason or "The work stopped because of an error.",
                    next_step="Go on, or cancel the distillation."
                    if cancelled
                    else job.next_step or "Go on to try again.",
                ),
            )
            return
        result: dict[str, Any] = job.result
        if result["end"] == "stopped":
            self.wait_for_a_person(
                row,
                Stopped(
                    code=result["code"], reason=result["reason"], next_step=result["next_step"]
                ),
            )
            return
        values: dict[str, Any] = {"job_id": None}
        action = None
        if result["end"] == "done" and job.kind == ANSWER:
            values["step"] = DistilStep.DATASET
            action = "distill.answers_collected"
        elif result["end"] == "done":
            values |= {
                "step": DistilStep.TRAINING,
                "state": DistilState.QUEUED,
                "dataset_version_id": result["version_id"],
            }
            action = "distill.dataset_made"
        self._service.change(row.id, action=action, **values)
        db.after_commit(lambda: self.advance(row.id))

    def _after_the_decision(self, row: RunRow, state: str) -> None:
        if state == GateState.APPROVED:
            self.go_on(row.id)
        elif state == GateState.REFUSED and row.step == DistilStep.REPORT:
            self.without_the_ordinary_one(row, "The decision about its training was “no”.")
        elif state == GateState.REFUSED:
            self._service.change(
                row.id,
                code="gate_refused",
                reason="The decision was “no”, so this step does not happen.",
                next_step="Read the reason under “Decisions”. Then cancel this distillation, or go "
                "on to ask again.",
            )

    def _wait_for_the_gate(self, row: RunRow, gate: GateOpenError) -> None:
        self.wait_for_a_person(
            row,
            Stopped(
                code=gate.code,
                reason=gate.detail,
                next_step="Open “Decisions”, look at the evidence and decide. The run goes on by "
                "itself after that.",
            ),
            gate_id=gate.gate_id,
        )


_NO_REASON = {"code": None, "reason": None, "next_step": None}


def _start_again(row: RunRow) -> dict[str, Any]:
    """What a paused step has to do once more, instead of going on with it."""
    match DistilStep(row.step):
        case DistilStep.TRAINING:  # One that did not finish is not worth going on with.
            return {"training_run_id": None}
        case DistilStep.REPORT if row.code == TEST_FAILED:
            return {"final_test_id": None, "final_attempt": row.final_attempt + 1}
        case DistilStep.REPORT if row.code == GENERAL_TEST_FAILED:
            return {"general_test_id": None, "final_attempt": row.final_attempt + 1}
        case _:
            return {}


def may_teach(row: RunRow) -> GateRequest:
    """What a person sees before a model writes training data, when the project asks for it."""
    spec = load_distil_file(row.run_file).distillation
    teachers = working(row)
    commits = {one.id: one.commit for one in spec.all_teachers}
    licences = {
        one.id: registry.get(Catalogue).licence_check(
            one.id,
            Purpose.TEACHER,
            project_id=row.project_id,
            line_id=row.line_id,
            only_look=True,
        )
        for one in teachers
    }
    evidence = [
        *(
            GateEvidence(
                label="Licence" if len(teachers) == 1 else f"Licence of {one.name}",
                value=licences[one.id].reason,
                is_ok=licences[one.id].allowed,
                screen_path=f"/catalogue/models/{one.id}",
            )
            for one in teachers
        ),
        *(
            GateEvidence(label=f"Part of {one.name}", value=f"{one.prompts:,} about {one.subject}")
            for one in teachers
            if len(teachers) > 1
        ),
        GateEvidence(
            label="Prompts that the student answers" if spec.is_on_policy else "Prompts to answer",
            value=f"{spec.prompts.use:,}",
        ),
        GateEvidence(label="Budget for teacher and training", value=spec.budget.money.show()),
    ]
    if row.test_result is not None:
        result = DistilTestResult.model_validate(row.test_result)
        evidence.append(
            GateEvidence(
                label="Test against the untuned student",
                value=result.headline,
                is_ok=result.outcome is DistilTestOutcome.PASSED,
                screen_path=f"/distill/runs/{row.id}",
            )
        )
    return GateRequest(
        kind=GateKind.TEACHER,
        project_id=row.project_id,
        line_id=row.line_id,
        title=f"Let {row.teacher_name} score the answers of {row.student_name} in its training"
        if spec.is_on_policy
        else f"Let {row.teacher_name} write training data for {row.student_name}",
        subjects=tuple(
            GateSubject(
                type="model",
                id=one.id,
                name=one.name,
                version=commits[one.id] or licences[one.id].terms_version or "unknown",
            )
            for one in teachers
        ),
        evidence=tuple(evidence),
        screen_path=f"/distill/runs/{row.id}",
    )


def _reference(version_id: str) -> DatasetRef:
    version = registry.get(Datasets).get_version(version_id)
    assert version.digest is not None
    return DatasetRef(version_id=version.id, digest=version.digest)


def _as_subject(teacher: TeacherOfRun) -> Subject:
    kind = registry.get(Catalogue).get_model(teacher.id).kind
    if kind is ModelKind.HOSTED:
        return Subject.hosted_model(teacher.id, label=teacher.name)
    if kind is ModelKind.TUNED:
        return Subject.version(teacher.id, label=teacher.name)
    return Subject.stock_model(teacher.id, label=teacher.name)


def _assessment(evaluation: Evaluation, run: EvaluationRun) -> Assessment | None:
    try:
        return evaluation.assess(run.id)
    except EvaluationError:  # Its rules cannot be read now. `gap` has the ones of a new line.
        return None


def test_as_it_is(run_id: str | None) -> EvaluationRun | None:
    """None when the test was not started or is gone."""
    try:
        return None if run_id is None else registry.get(Evaluation).get_run(run_id)
    except RunNotFoundError:
        return None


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

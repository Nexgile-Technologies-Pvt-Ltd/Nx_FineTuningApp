"""The last step of a distillation: test the student, train and test an ordinary fine-tune beside
it, and say whether the distillation was worth it (DST-7).

The student comes first, so its result is there while the ordinary fine-tune still trains. The two
never use the GPU at the same time. Nothing that goes wrong with the ordinary one stops the run:
its column then says why it is empty.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import replace
from typing import TYPE_CHECKING

from nx_engine.contracts.datasets import Datasets, DatasetsError, Split
from nx_engine.contracts.distill import (
    DistilState,
    DistilStep,
    load_distil_file,
    ordinary_run_of,
)
from nx_engine.contracts.evaluation import (
    Evaluation,
    EvaluationError,
    EvaluationRun,
    RunComparison,
    RunState,
    Subject,
)
from nx_engine.contracts.projects import Outcome
from nx_engine.contracts.registry import GateOpenError, Registry, Version
from nx_engine.contracts.training import Run as TrainingRun
from nx_engine.contracts.training import RunSpec, Training, TrainingError
from nx_engine.contracts.training import RunState as TrainingState
from nx_engine.core import registry
from nx_engine.core.types import utc_now

from .general import (
    DistilColumnState,
    DistilGeneral,
    DistilRepairReport,
    DistilRepairVerdict,
    DistilWhen,
    TestUsed,
    not_there,
)
from .models import RunRow
from .plan import about_the_judge, problem_of
from .repair import general_test_of, report_of_the_repair, result_of
from .report import (
    DistilReport,
    DistilRole,
    DistilVerdict,
    Entry,
    Pairs,
    report_of,
)
from .several import as_one, pooled, teachers_of, working
from .teacher import Stopped

if TYPE_CHECKING:
    from .service import DistillService

TEST_FAILED = "final_test_failed"
GENERAL_TEST_FAILED = "general_test_failed"
_ENDED = (RunState.FAILED, RunState.CANCELLED)


class Comparison:
    def __init__(self, service: DistillService) -> None:
        self._service = service

    def advance(self, row: RunRow) -> Stopped | None:
        """Do what is still missing, and end the run when everything has a result. Returns why a
        person is needed, and raises `GateOpenError` when the project wants a decision first."""
        evaluation = registry.get(Evaluation)
        try:
            test = self._test_of_the_student(evaluation, row)
        except EvaluationError as error:
            return Stopped(code=TEST_FAILED, reason=error.detail, next_step=error.next_step)
        if test is None:
            return None
        if test.state in _ENDED:
            return Stopped(
                code=TEST_FAILED,
                reason=f"The test of the student did not finish. {test.failure_reason or ''}".strip(),
                next_step="Open the test run under Evaluation and look at the reason. Then go on "
                "to test again.",
            )
        if test.state is not RunState.SUCCEEDED:
            return None
        general = self._general_test(evaluation, self._service.row(row.id))
        if isinstance(general, Stopped):
            return general
        row = self._service.row(row.id)
        if row.ordinary_end is None and not self._ordinary_has_ended(evaluation, row):
            return None
        if general:
            self._finish(self._service.row(row.id))
        return None

    # --- the student ---------------------------------------------------------------

    def _test_of_the_student(self, evaluation: Evaluation, row: RunRow) -> EvaluationRun | None:
        """None until the registry has made a version of the training."""
        if row.final_test_id is not None:
            return evaluation.get_run(row.final_test_id)
        version = _version_of(row.training_run_id)
        if version is None:
            return None
        test = self._test(evaluation, row, version, _name_of_the_student(row), "student")
        self._service.change(
            row.id, state=DistilState.RUNNING, version_id=version.id, final_test_id=test.id
        )
        return test

    @staticmethod
    def _test(
        evaluation: Evaluation, row: RunRow, version: Version, label: str, who: str
    ) -> EvaluationRun:
        """The same version of the same test set as before the training, so the same graders. The
        blind cases stay closed, because the first two tests did not use them either."""
        assert row.test_set_id is not None
        return evaluation.run(
            row.test_set_id,
            Subject.version(version.id, label=label),
            test_set_version=row.test_set_version,
            trigger=f"Distillation “{row.name}”"[:200],
            idempotency_key=f"distill:{row.id}:final:{row.final_attempt}:{who}",
        )

    # --- general skills --------------------------------------------------------------

    def _general_test(self, evaluation: Evaluation, row: RunRow) -> bool | Stopped:
        """Whether nothing is left to wait for. A distillation ends without this test when it goes
        wrong, and says why. A repair says nothing without it, so a person is asked."""
        if row.general_end is not None:
            return True
        if not load_distil_file(row.run_file).distillation.general_skills:
            return True
        try:
            if row.general_test_id is None:
                test = self._begin_the_general_test(evaluation, row)
            else:
                test = evaluation.get_run(row.general_test_id)
        except Exception as error:
            problem = problem_of(error)
            if problem is None:
                raise
            return self._without_general(row, problem.detail, problem.next_step)
        if test.state in _ENDED:
            return self._without_general(
                row,
                f"The test of general skills did not finish. {test.failure_reason or ''}".strip(),
                "Open the test run under Evaluation and look at the reason. Then test there again.",
            )
        return test.state is RunState.SUCCEEDED

    def _begin_the_general_test(self, evaluation: Evaluation, row: RunRow) -> EvaluationRun:
        assert row.version_id is not None
        if row.general_before_id is not None:  # The same tests as before the repair.
            before = evaluation.get_run(row.general_before_id)
            set_id, version = before.test_set_id, before.test_set_version
        else:
            test_set = evaluation.add_general_set(row.line_id)
            set_id, version = test_set.id, test_set.version
        test = evaluation.run(
            set_id,
            Subject.version(row.version_id, label=_name_of_the_student(row)),
            test_set_version=version,
            trigger=f"Distillation “{row.name}”"[:200],
            idempotency_key=f"distill:{row.id}:general:{row.final_attempt}",
        )
        self._service.change(row.id, state=DistilState.RUNNING, general_test_id=test.id)
        return test

    def _without_general(self, row: RunRow, reason: str, next_step: str) -> bool | Stopped:
        why = Stopped(code=GENERAL_TEST_FAILED, reason=reason, next_step=next_step)
        if row.repairs_run_id is not None:
            return replace(why, next_step=f"{next_step} Then go on.")
        self._service.change(
            row.id, action="distill.general_test_left_out", general_end=why.as_data()
        )
        return True

    def general(self, row: RunRow) -> DistilGeneral | None:
        """What is known now about general skills, before and after. None when nobody asked for it
        and nobody has tested it since."""
        if row.step != DistilStep.REPORT or row.repairs_run_id is not None:
            return None
        if row.report is not None:
            stored = DistilReport.model_validate(row.report).general
            if stored is not None and stored.state is DistilColumnState.DONE:
                return stored
            later = general_test_of(row)  # Somebody can test it under Evaluation too.
            return stored if later is None else result_of(later)
        if not load_distil_file(row.run_file).distillation.general_skills:
            return None
        if row.general_end is not None:
            why = Stopped(**row.general_end)
            return not_there(DistilColumnState.NOT_DONE, why.reason, why.next_step or None)
        return _general_so_far(registry.get(Evaluation), row.general_test_id)

    # --- the ordinary fine-tune ------------------------------------------------------

    def _ordinary_has_ended(self, evaluation: Evaluation, row: RunRow) -> bool:
        spec = ordinary_run_of(load_distil_file(row.run_file))
        if spec is None:
            return True
        training = registry.get(Training)
        try:
            if row.ordinary_run_id is None:
                run = _trained_before(training, row.line_id, spec) or training.launch(
                    spec, project_id=row.project_id, line_id=row.line_id
                )
                self._service.change(row.id, state=DistilState.RUNNING, ordinary_run_id=run.id)
            else:
                run = training.get_run(row.ordinary_run_id)
            if run.state in (TrainingState.FAILED, TrainingState.CANCELLED):
                how = "was cancelled" if run.state is TrainingState.CANCELLED else "failed"
                return self._without(
                    row, "training_ended", f"Its training {how}. {run.reason or ''}", run.next_step
                )
            if run.state is not TrainingState.SUCCEEDED:
                return False
            if row.ordinary_test_id is None:
                version = _version_of(run.id)
                if version is None:
                    return False
                test = self._test(evaluation, row, version, "Ordinary fine-tune", "ordinary")
                self._service.change(
                    row.id,
                    state=DistilState.RUNNING,
                    ordinary_version_id=version.id,
                    ordinary_test_id=test.id,
                )
            else:
                test = evaluation.get_run(row.ordinary_test_id)
        except GateOpenError:
            raise
        except Exception as error:
            problem = problem_of(error)
            if problem is None:
                raise
            return self._without(row, problem.code, problem.detail, problem.next_step)
        if test.state in _ENDED:
            return self._without(
                row,
                TEST_FAILED,
                f"Its test did not finish. {test.failure_reason or ''}",
                "Open the test run under Evaluation and look at the reason.",
            )
        return test.state is RunState.SUCCEEDED

    def _without(self, row: RunRow, code: str, reason: str, next_step: str | None) -> bool:
        """Its column stays empty, with this reason."""
        why = Stopped(code=code, reason=reason.strip(), next_step=next_step or "")
        self._service.change(row.id, action="distill.ordinary_left_out", ordinary_end=why.as_data())
        return True

    def do_without(self, row: RunRow, reason: str) -> None:
        """A person does not want to wait for it. What runs for it now stops."""
        self._without(row, "left_out", reason, None)
        self.stop_the_ordinary_one(row)

    @staticmethod
    def stop_the_ordinary_one(row: RunRow) -> None:
        if row.ordinary_run_id is not None:
            with suppress(TrainingError):  # It has ended in the meantime.
                registry.get(Training).cancel(row.ordinary_run_id)
        if row.ordinary_test_id is not None:
            with suppress(EvaluationError):
                registry.get(Evaluation).cancel_run(row.ordinary_test_id)

    # --- the end -----------------------------------------------------------------------

    def _finish(self, row: RunRow) -> None:
        if row.repairs_run_id is not None:
            self._finish_the_repair(row)
            return
        report = self.report(row)
        assert report is not None
        self._service.change(
            row.id,
            action="distill.run_finished",
            details={
                "verdict": report.verdict,
                "gap_closed": None if report.closed is None else f"{report.closed.percent:g}%",
            },
            state=DistilState.SUCCEEDED,
            code=None,
            reason=None,
            next_step=None,
            report=report.model_dump(mode="json"),
            ended_at=utc_now(),
        )
        bad = report.verdict in (DistilVerdict.STUDENT_WORSE, DistilVerdict.INCOMPLETE)
        self._service.log(
            row.line_id,
            row.id,
            Outcome.INFO if bad else Outcome.SUCCEEDED,
            f"The distillation has ended. {report.headline}",
            report.detail,
        )

    def _finish_the_repair(self, row: RunRow) -> None:
        report = self.repair_report(row)
        assert report is not None and report.verdict is not None
        self._service.change(
            row.id,
            action="distill.run_finished",
            details={"verdict": report.verdict, "repairs": row.repairs_run_id},
            state=DistilState.SUCCEEDED,
            code=None,
            reason=None,
            next_step=None,
            report=report.model_dump(mode="json"),
            ended_at=utc_now(),
        )
        good = report.verdict in (DistilRepairVerdict.WON_BACK, DistilRepairVerdict.PARTLY_WON_BACK)
        self._service.log(
            row.line_id,
            row.id,
            Outcome.SUCCEEDED if good else Outcome.INFO,
            f"The repair has ended. {report.headline}",
            report.detail,
        )

    # --- the report ------------------------------------------------------------------------

    def repair_report(self, row: RunRow) -> DistilRepairReport | None:
        """The student before and after its repair. None before it has been trained, and for a
        distillation that repairs nothing."""
        if row.repairs_run_id is None or row.step != DistilStep.REPORT:
            return None
        if row.report is not None:
            return DistilRepairReport.model_validate(row.report)
        return report_of_the_repair(row)

    def report(self, row: RunRow) -> DistilReport | None:
        """What is known now. None before the student has been trained."""
        if row.repairs_run_id is not None:
            return None
        if row.report is not None:
            return DistilReport.model_validate(row.report)
        if row.step != DistilStep.REPORT or row.test_set_id is None:
            return None
        evaluation = registry.get(Evaluation)
        entries = [
            _tested(evaluation, DistilRole.UNTUNED, row.student_name, row.student_test_id),
            self._ordinary_entry(evaluation, row),
            self._student_entry(evaluation, row),
            self._teacher_entry(evaluation, row),
        ]
        runs = {entry.role: entry.run for entry in entries if entry.run is not None}

        def compared(ours: DistilRole, theirs: DistilRole) -> RunComparison | None:
            if ours not in runs or theirs not in runs:
                return None
            return evaluation.compare_runs(runs[ours].id, runs[theirs].id)

        others: list[DistilRole] = [one for one in DistilRole if one != DistilRole.STUDENT]
        pairs = {
            role: found
            for role in others
            if (found := compared(DistilRole.STUDENT, role)) is not None
        }
        test_set = evaluation.get_test_set(row.test_set_id, version=row.test_set_version)
        return report_of(
            entries,
            self._pairs_of_several(evaluation, row, runs, pairs)
            if row.teachers
            else Pairs(student=pairs, teacher=compared(DistilRole.TEACHER, DistilRole.UNTUNED)),
            TestUsed(id=test_set.id, name=test_set.name, version=test_set.version),
            notes=[
                *(
                    note
                    for one in working(row)
                    for note in about_the_judge(test_set, one.id, one.name)
                ),
                *(
                    f"{one.name} was left out, so nobody taught the student about {one.subject}. "
                    f"{one.left_out}"
                    for one in teachers_of(row)
                    if one.left_out
                ),
            ],
            general=self.general(row),
        )

    def _teacher_entry(self, evaluation: Evaluation, row: RunRow) -> Entry:
        """Several teachers are one column, each with the cases of its own categories."""
        role = DistilRole.TEACHER
        found = [
            _tested(evaluation, role, one.name, one.test_id)
            for one in (working(row) if row.teachers else teachers_of(row))
        ]
        if not row.teachers:
            return found[0]
        missing = next((one for one in found if one.run is None), None)
        if missing is not None:
            return replace(missing, name=row.teacher_name)
        assert row.student_test_id is not None
        tests = {
            one.id: entry.run
            for one, entry in zip(working(row), found, strict=True)
            if entry.run is not None
        }
        untuned = evaluation.get_run(row.student_test_id)
        choice = load_distil_file(row.run_file).distillation
        together = as_one(working(row), choice, tests, untuned, evaluation.compare_runs)
        return replace(found[0], name=row.teacher_name, run=together.teacher)

    @staticmethod
    def _pairs_of_several(
        evaluation: Evaluation,
        row: RunRow,
        runs: Mapping[DistilRole, EvaluationRun],
        pairs: Mapping[DistilRole, RunComparison],
    ) -> Pairs:
        """The comparisons with the teachers, put together from the categories of each one."""
        others = dict(pairs)
        others.pop(DistilRole.TEACHER, None)
        student, untuned = runs.get(DistilRole.STUDENT), runs.get(DistilRole.UNTUNED)
        if student is None or untuned is None or DistilRole.TEACHER not in runs:
            return Pairs(student=others)
        choice = load_distil_file(row.run_file).distillation
        tests = {
            one.id: evaluation.get_run(one.test_id)
            for one in working(row)
            if one.test_id is not None
        }
        gap = as_one(working(row), choice, tests, untuned, evaluation.compare_runs)
        rest = {
            name: found
            for name in gap.teacher_of
            if (
                found := evaluation.compare_runs(
                    student.id, tests[choice.teacher_for(name).id].id
                ).slices.get(name)
            )
            is not None
        }
        gain = pairs.get(DistilRole.UNTUNED)
        return Pairs(
            student={**others, DistilRole.TEACHER: pooled(rest)},
            teacher=gap.compared,
            taught=None
            if gain is None
            else pooled(
                {name: pair for name, pair in gain.slices.items() if name in gap.teacher_of}
            ),
            teacher_of=gap.teacher_of,
        )

    def _student_entry(self, evaluation: Evaluation, row: RunRow) -> Entry:
        found = _tested(
            evaluation,
            DistilRole.STUDENT,
            _name_of_the_student(row),
            row.final_test_id,
            waits="The student is trained, and waits for its place in the model registry."
            if row.final_test_id is None
            else "The student is tested now.",
        )
        return replace(
            found,
            rows=_rows_of_the_student(row),
            version_id=row.version_id,
            training_run_id=row.training_run_id,
        )

    def _ordinary_entry(self, evaluation: Evaluation, row: RunRow) -> Entry:
        name = "Ordinary fine-tune"
        chosen = load_distil_file(row.run_file).distillation.ordinary
        if chosen is None:
            return self._no_ordinary_one(row, name)
        if row.ordinary_end is not None:
            why = Stopped(**row.ordinary_end)
            found = Entry(
                role=DistilRole.ORDINARY,
                name=name,
                state=DistilColumnState.NOT_DONE,
                reason=why.reason,
                next_step=why.next_step or None,
            )
        else:
            if row.ordinary_test_id is not None:
                waits = "The ordinary fine-tune is tested now."
            elif row.ordinary_run_id is not None:
                waits = "The ordinary fine-tune is trained now."
            else:
                waits = "The ordinary fine-tune starts when the student has been tested."
            found = _tested(
                evaluation, DistilRole.ORDINARY, name, row.ordinary_test_id, waits=waits
            )
        return replace(
            found,
            rows=_training_rows(chosen.version_id),
            version_id=row.ordinary_version_id,
            training_run_id=row.ordinary_run_id,
        )

    def _no_ordinary_one(self, row: RunRow, name: str) -> Entry:
        """Whether it was not possible, or not wanted."""
        choice = load_distil_file(row.run_file).distillation
        could = self._service.labelled.suggest(
            self._service.prompts.get(row.prompt_set_id),
            None if choice.experts is None else choice.experts.version_id,
            row.line_id,
            self._service.planner.test_set(row.line_id),
        )
        if could.found is not None:
            return Entry(
                role=DistilRole.ORDINARY,
                name=name,
                state=DistilColumnState.NOT_DONE,
                reason=f"This run was started without it, although “{could.found.name}” has "
                f"{could.found.rows:,} answers that people wrote.",
                next_step="Choose that dataset for the comparison when you start again.",
            )
        return Entry(
            role=DistilRole.ORDINARY,
            name=name,
            state=DistilColumnState.NOT_POSSIBLE,
            reason=f"There are no answers of people to train on. {could.why_not}".strip(),
            next_step="Add a dataset with such answers, freeze it, and choose it for the "
            "comparison when you start again.",
        )


def _tested(
    evaluation: Evaluation, role: DistilRole, name: str, test_id: str | None, *, waits: str = ""
) -> Entry:
    """One of the four with its test, as far as it has got."""
    try:
        run = None if test_id is None else evaluation.get_run(test_id)
    except EvaluationError as error:  # Somebody deleted it.
        return Entry(
            role=role,
            name=name,
            state=DistilColumnState.NOT_DONE,
            reason=error.detail,
            test_run_id=test_id,
        )
    if run is None or not run.is_finished:
        return Entry(role=role, name=name, reason=waits or None, test_run_id=test_id)
    if run.state in _ENDED:
        return Entry(
            role=role,
            name=name,
            state=DistilColumnState.NOT_DONE,
            reason=f"Its test did not finish. {run.failure_reason or ''}".strip(),
            test_run_id=test_id,
        )
    return Entry(role=role, name=name, state=DistilColumnState.DONE, run=run, test_run_id=test_id)


def _name_of_the_student(row: RunRow) -> str:
    return f"{row.student_name}, {'distilled' if row.repairs_run_id is None else 'repaired'}"


def _general_so_far(evaluation: Evaluation, test_id: str | None) -> DistilGeneral:
    working = DistilColumnState.WORKING
    if test_id is None:
        return not_there(working, "General skills are tested when the student has its test.")
    runs = {DistilWhen.DISTILLED: test_id}
    try:
        run = evaluation.get_run(test_id)
    except EvaluationError as error:  # Somebody deleted it.
        return not_there(
            DistilColumnState.NOT_DONE, error.detail, error.next_step or None, runs=runs
        )
    if run.state in _ENDED:
        reason = f"The test of general skills did not finish. {run.failure_reason or ''}".strip()
        return not_there(DistilColumnState.NOT_DONE, reason, runs=runs)
    if not run.is_finished:
        return not_there(
            working, "General skills are tested now, before and after the training.", runs=runs
        )
    return result_of(run)


def _version_of(run_id: str | None) -> Version | None:
    return None if run_id is None else registry.get(Registry).find_by_run(run_id)


def _trained_before(training: Training, line_id: str, spec: RunSpec) -> TrainingRun | None:
    """The same training can be there already: from the time before the app stopped, or because
    somebody tuned this model on these answers. Then nobody has to wait for it again."""
    for run in training.list_runs(line_id):
        if run.state in (TrainingState.FAILED, TrainingState.CANCELLED):
            continue
        # The name, the place and the checkpoints change nothing in what is learned.
        same = {name: getattr(run.spec, name) for name in ("name", "target", "checkpoints")}
        if spec.model_copy(update=same) == run.spec:
            return run
    return None


def _rows_of_the_student(row: RunRow) -> int | None:
    """In an on-policy run, each of several teachers has its own questions."""
    versions = {one.dataset_version_id for one in teachers_of(row)} - {None}
    counts = [_training_rows(it) for it in versions or {row.dataset_version_id}]
    known = [count for count in counts if count is not None]
    return sum(known) if len(known) == len(counts) else None


def _training_rows(version_id: str | None) -> int | None:
    if version_id is None:
        return None
    try:
        return registry.get(Datasets).get_version(version_id).rows_by_split.get(Split.TRAIN, 0)
    except DatasetsError:  # Somebody deleted it.
        return None

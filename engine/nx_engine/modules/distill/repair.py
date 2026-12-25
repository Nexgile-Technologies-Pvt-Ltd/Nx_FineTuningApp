"""Win back general skills that a distillation cost (DST-12).

The student goes on from its own adapter. Its teacher is the model that it was before any tuning,
the prompts are general ones, and beside them it sees the rows of its task again. What comes out
is a new version. The old one stays, and nobody chooses between them by itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nx_engine.contracts.catalogue import ModelEntry
from nx_engine.contracts.distill import (
    DistillError,
    DistilRunNotFoundError,
    DistilSpec,
    DistilState,
    Repair,
    load_distil_file,
)
from nx_engine.contracts.evaluation import (
    Evaluation,
    EvaluationError,
    EvaluationRun,
    RunComparison,
    RunState,
    TestSetKind,
)
from nx_engine.contracts.registry import Registry, RegistryError, Version
from nx_engine.contracts.training import StartFrom, TargetKind
from nx_engine.core import db, registry
from nx_engine.core.types import Id

from .general import (
    DistilColumnState,
    DistilGeneral,
    DistilRepairReport,
    DistilRules,
    DistilWhen,
    TestUsed,
    general_of,
    judge_the_repair,
    not_there,
    rules_of,
    task_of,
    words_of_the_repair,
)
from .models import RunRow
from .money import Answer, DistilProblem
from .own import OwnVersions, out_of_use

EPOCHS = 1.0
"""The student knows its task already, so one pass over the rows is enough to begin with
(proposed). More of them cost more of what it has learned."""

START_AGAIN = "Open the first distillation, and start the repair from there."


@dataclass(frozen=True, slots=True, kw_only=True)
class FirstRun:
    """The earlier distillation, and what a repair needs from it."""

    row: RunRow
    version: Version
    start_from: StartFrom | None
    """Its adapter. None for a whole model, and when the training is gone."""
    general: EvaluationRun | None
    """The finished test of its general skills."""

    @property
    def repair(self) -> Repair:
        return Repair(run_id=self.row.id, version_id=self.version.id)


def first_run(run_id: str, own: OwnVersions, line_id: str) -> FirstRun:
    """Raises `DistillError` when there is no student to repair."""
    with db.read_session() as session:
        row = session.get(RunRow, run_id)
    if row is None or row.line_id != line_id:
        raise DistilRunNotFoundError("This model line has no such distillation to repair.")
    version = _version_of(row)
    if row.state != DistilState.SUCCEEDED or version is None:
        raise DistillError(
            f"“{row.name}” has not ended with a student that could be repaired.",
            code="distill.repair_too_early",
            status=409,
            next_step="Wait until it has ended, or choose another distillation.",
        )
    return FirstRun(
        row=row, version=version, start_from=own.adapter_of(version), general=general_test_of(row)
    )


def _version_of(row: RunRow) -> Version | None:
    if row.version_id is None:
        return None
    try:
        return registry.get(Registry).get(row.version_id)
    except RegistryError:
        return None


def general_test_of(row: RunRow) -> EvaluationRun | None:
    """The one of the run, or else the newest that somebody started under Evaluation."""
    evaluation = registry.get(Evaluation)

    def is_good(run: EvaluationRun) -> bool:
        base = run.against_base
        return run.state is RunState.SUCCEEDED and base is not None and base.available

    if row.general_test_id is not None:
        try:
            run = evaluation.get_run(row.general_test_id)
        except EvaluationError:
            run = None
        if run is not None and is_good(run):
            return run
    if row.version_id is None:
        return None
    general = {
        one.id for one in evaluation.list_test_sets(row.line_id) if one.kind is TestSetKind.GENERAL
    }
    found = evaluation.list_runs(row.line_id, version_id=row.version_id)
    return next((run for run in found if run.test_set_id in general and is_good(run)), None)


def result_of(test: EvaluationRun) -> DistilGeneral:
    return general_of(_used(registry.get(Evaluation), test), test)


def _used(evaluation: Evaluation, test: EvaluationRun) -> TestUsed:
    test_set = evaluation.get_test_set(test.test_set_id, version=test.test_set_version)
    return TestUsed(id=test_set.id, name=test_set.name, version=test_set.version)


def why_not(first: FirstRun, own: OwnVersions) -> DistilProblem | None:
    """Why the student of this distillation cannot be repaired, whatever is chosen."""
    if (gone := out_of_use(first.version)) is not None:
        return DistilProblem(
            code="distill.repair_version_out_of_use",
            detail=f"The student of “{first.row.name}” {gone}",
            next_step="Choose another distillation.",
        )
    if first.start_from is None:
        return DistilProblem(
            code="distill.repair_needs_adapter",
            detail=f"The student of “{first.row.name}” is a whole model, or its training was "
            "deleted. A repair goes on from an adapter.",
            next_step="Distil again, with general prompts beside those of the task.",
        )
    if first.general is None:
        return DistilProblem(
            code="distill.repair_needs_general_test",
            detail=f"Nobody has tested the general skills of the student of “{first.row.name}”, so "
            "nobody knows whether something was lost.",
            next_step="Open Evaluation, run the tests of general skills with this version, and "
            "come back.",
        )
    return None


class DistilRepairOffer(Answer):
    """What the form for a repair begins with."""

    problem: DistilProblem | None
    """Why the student cannot be repaired. None when it can."""
    first_run_id: Id
    first_name: str
    teacher_id: str
    """The model before any tuning. It is the base model of the student too."""
    base_name: str
    expert_version_id: Id | None
    """The rows of the task that the student has learned from. None when they have no answers."""
    lost: list[str]
    """The names of the skills that clearly dropped."""
    epochs: float


def offer_of(row: RunRow, problem: DistilProblem | None) -> DistilRepairOffer:
    spec = load_distil_file(row.run_file)
    general = None if problem is not None else general_test_of(row)
    return DistilRepairOffer(
        problem=problem,
        first_run_id=row.id,
        first_name=row.name,
        teacher_id=row.student_id,
        base_name=row.student_name,
        # An on-policy student learned from questions, and nobody wrote their answers down.
        expert_version_id=None if spec.distillation.is_on_policy else row.dataset_version_id,
        lost=[] if general is None else result_of(general).lost,
        epochs=EPOCHS,
    )


def problems_of(
    spec: DistilSpec, first: FirstRun, teacher: ModelEntry, own: OwnVersions
) -> list[DistilProblem]:
    """Also for a run file that somebody wrote by hand."""
    problem = why_not(first, own)
    if problem is not None:
        return [problem]
    base = first.version.base
    fits = (
        spec.distillation.repairs == first.repair
        and spec.run.base_model.id == base.model_id
        and spec.run.start_from == first.start_from
    )
    if not fits:
        return [
            DistilProblem(
                code="distill.repair_of_something_else",
                detail=f"The run file does not go on from the student of “{first.row.name}”.",
                next_step=START_AGAIN,
            )
        ]
    before = load_distil_file(first.row.run_file).run.target.kind
    if (before is TargetKind.LOCAL_APPLE) != (spec.run.target.kind is TargetKind.LOCAL_APPLE):
        return [
            DistilProblem(
                code="distill.repair_on_another_system",
                detail="An adapter that was trained on a Mac goes on only on a Mac, and any other "
                "only on another computer.",
                next_step="Train on the same kind of computer as in the first distillation.",
            )
        ]
    if teacher.id != base.model_id:
        return [
            DistilProblem(
                code="distill.repair_needs_the_base_model",
                detail=f"General skills come back from the model before any tuning, {base.name}. "
                f"{teacher.name} is another one.",
                next_step=f"Choose {base.name} as the teacher.",
            )
        ]
    return []


def warnings_of(spec: DistilSpec, first: FirstRun) -> list[str]:
    warnings = []
    if first.general is not None and not result_of(first.general).is_lost:
        warnings.append(
            "The first distillation shows no clear drop in general skills, so there may be nothing "
            "to win back. A repair can only cost something then."
        )
    if spec.distillation.experts is None:
        warnings.append(
            "The student does not see the rows of its task again, so it can forget a part of it. "
            "Choose the dataset that it learned from."
        )
    return warnings


def values_of(first: FirstRun) -> dict[str, Any]:
    """For the row of the new run. The model before any tuning has done the test of the task
    already, and so has the student before its repair. They are the teacher and the student."""
    assert first.general is not None
    return {
        "repairs_run_id": first.row.id,
        "general_before_id": first.general.id,
        "test_set_version": first.row.test_set_version,
        "teacher_test_id": first.row.student_test_id
        if first.row.repairs_run_id is None
        else first.row.teacher_test_id,
        "student_test_id": first.row.final_test_id,
    }


# --- the report ----------------------------------------------------------------------------------


def report_of_the_repair(row: RunRow) -> DistilRepairReport:
    """What is known now, from the tests before the repair and after it."""
    assert row.repairs_run_id is not None and row.test_set_id is not None
    evaluation = registry.get(Evaluation)
    ids = {
        DistilWhen.BEFORE_TUNING: row.teacher_test_id,
        DistilWhen.DISTILLED: row.student_test_id,
        DistilWhen.REPAIRED: row.final_test_id,
    }
    runs = {when: run for when, test_id in ids.items() if (run := _finished(evaluation, test_id))}
    since: dict[DistilWhen, RunComparison] = {
        when: evaluation.compare_runs(run.id, runs[DistilWhen.BEFORE_TUNING].id)
        for when, run in runs.items()
        if when is not DistilWhen.BEFORE_TUNING and DistilWhen.BEFORE_TUNING in runs
    }
    task, categories = task_of(runs, since, _what_it_did(evaluation, runs))
    general = _general(evaluation, row)
    rules: dict[DistilWhen, DistilRules] = {
        when: found
        for when, run in runs.items()
        if when is not DistilWhen.BEFORE_TUNING and (found := _rules(evaluation, run))
    }
    test_set = evaluation.get_test_set(row.test_set_id, version=row.test_set_version)
    verdict, words = None, (_what_happens_now(row), "", "")
    if DistilWhen.REPAIRED in runs and general.state is not DistilColumnState.WORKING:
        verdict = judge_the_repair(task, general, rules)
        words = words_of_the_repair(verdict, task, general, rules)
    versions = {
        DistilWhen.DISTILLED: load_distil_file(row.run_file).distillation.repairs,
        DistilWhen.REPAIRED: row.version_id,
    }
    return DistilRepairReport(
        is_final=verdict is not None,
        verdict=verdict,
        headline=words[0],
        detail=words[1],
        next_step=words[2],
        first_run_id=row.repairs_run_id,
        versions={
            when: found.version_id if isinstance(found, Repair) else found
            for when, found in versions.items()
            if found is not None
        },
        test_set_id=test_set.id,
        test_set_name=test_set.name,
        test_set_version=test_set.version,
        task=task,
        categories=categories,
        rules=rules,
        test_run_ids={when: test_id for when, test_id in ids.items() if test_id is not None},
        general=general,
    )


def _finished(evaluation: Evaluation, test_id: str | None) -> EvaluationRun | None:
    if test_id is None:
        return None
    try:
        run = evaluation.get_run(test_id)
    except EvaluationError:  # Somebody deleted it.
        return None
    return run if run.state is RunState.SUCCEEDED else None


def _what_it_did(
    evaluation: Evaluation, runs: Mapping[DistilWhen, EvaluationRun]
) -> RunComparison | None:
    before, after = runs.get(DistilWhen.DISTILLED), runs.get(DistilWhen.REPAIRED)
    if before is None or after is None:
        return None
    return evaluation.compare_runs(after.id, before.id)


def _general(evaluation: Evaluation, row: RunRow) -> DistilGeneral:
    before = _finished(evaluation, row.general_before_id)
    after = _finished(evaluation, row.general_test_id)
    if before is None:
        return not_there(
            DistilColumnState.NOT_DONE,
            "The test of general skills from before the repair is gone.",
            "Test the version from before the repair again, then start the repair again.",
        )
    if after is None:
        return result_of(before).model_copy(
            update={"state": DistilColumnState.WORKING, "reason": _what_happens_now(row)}
        )
    return general_of(
        _used(evaluation, after), before, after, evaluation.compare_runs(after.id, before.id)
    )


def _rules(evaluation: Evaluation, run: EvaluationRun) -> DistilRules | None:
    try:
        return rules_of(evaluation.assess(run.id))
    except EvaluationError:  # Its rules cannot be read now.
        return None


def _what_happens_now(row: RunRow) -> str:
    if row.final_test_id is None:
        return "The student is trained, and waits for its place in the model registry."
    if row.general_test_id is None:
        return "The repaired student is tested on its task now."
    return "The general skills of the repaired student are tested now."

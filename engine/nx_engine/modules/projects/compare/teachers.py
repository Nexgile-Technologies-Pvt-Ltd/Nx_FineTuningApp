"""How closely a student follows its teacher, by training step and by category (VIS-12).

Two measures, and both work with a teacher that gives nothing but written answers:

- By category: both answered the same test. Did they get the same cases right and wrong?
- By training step: how likely the student finds the teacher's answers that were held back from
  its training. That is the loss of the check, put into words: `exp(-loss)`.

A teacher that also says how likely it finds each token allows a third one: how often both have the
same first choice. The training reports it as `same_token_share` (#117). A teacher that wrote no
answers, and only scored the words of its student, allows nothing else by training step.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from nx_engine.contracts.distill import Distill, DistilRun, DistilState
from nx_engine.contracts.evaluation import (
    Difference,
    Evaluation,
    EvaluationError,
    EvaluationRun,
    PairedComparison,
    RunState,
)
from nx_engine.contracts.projects import ProjectsError
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.contracts.training import (
    Event,
    RowsEvent,
    StageEndEvent,
    Training,
    TrainingError,
    ValidationEvent,
)
from nx_engine.core import registry

from ..service import ProjectsService
from .views import (
    Agreement,
    AgreementSlice,
    Distillation,
    LearningStep,
    Missing,
    StudentAndTeacher,
    TestUsed,
    TokenStep,
)

SAME_TOKENS = "same_token_share"


class DistillationNotFoundError(ProjectsError):
    code = "projects.distillation_not_found"
    status = 404
    next_step = "Load the page again, and choose one of the distillations in the list."


def read(service: ProjectsService, line_id: str, run_id: str | None) -> StudentAndTeacher:
    line = service.get_line(line_id)
    runs = registry.get(Distill).list_runs(line.id)
    if run_id is None:
        # The newest one that has something to show.
        run = next((it for it in runs if it.final_test_id), runs[0] if runs else None)
    else:
        run = next((it for it in runs if it.id == run_id), None)
        if run is None:
            raise DistillationNotFoundError("This model line has no such distillation.")
    answer = StudentAndTeacher(
        line_id=line.id,
        runs=[Distillation(id=it.id, name=it.name, created_at=it.created_at) for it in runs],
        run_id=run.id if run else None,
        student=None,
        student_version_id=run.version_id if run else None,
        teacher=None,
        test=None,
        overall=None,
        slices=[],
        student_run_id=None,
        teacher_run_id=None,
        no_cases=None,
        training_run_id=run.training_run_id if run else None,
        held_back_rows=None,
        has_expert_rows=False,
        steps=[],
        no_steps=None,
        has_token_scores=False,
        token_steps=[],
        is_sample_data=any(
            registry.current().source(name) == "fake"
            for name in ("distill", "evaluation", "training")
        ),
    )
    if run is None:
        nothing = Missing(
            reason="No model of this line has learned from a teacher.",
            next_step="Start a distillation, if a larger model answers better than yours.",
            screen_path=f"/distill?line={line.id}",
        )
        return answer.model_copy(update={"no_cases": nothing, "no_steps": nothing})
    changes = _by_category(run) | _by_step(run)
    if run.sample:
        changes["is_sample_data"] = True
    return answer.model_copy(update=changes)


# --- By category ----------------------------------------------------------------------------------


def _by_category(run: DistilRun) -> dict[str, object]:
    evaluation = registry.get(Evaluation)
    teacher = _finished(evaluation, run.teacher_test_id)
    student = _finished(evaluation, run.final_test_id)
    known: dict[str, object] = {
        "teacher": teacher.subject.label if teacher else run.spec.distillation.teacher.id,
        "student": _student_name(run),
        "teacher_run_id": teacher.id if teacher else None,
        "student_run_id": student.id if student else None,
    }
    if teacher is None:
        reason = "There is no finished test of the teacher."
        return known | {"no_cases": Missing(reason=reason, screen_path=f"/distill/runs/{run.id}")}
    if student is None:
        reason = (
            "The student has not been tested after its training."
            if run.state.is_final
            else "The student is tested after its training."
        )
        return known | {"no_cases": Missing(reason=reason, screen_path=f"/distill/runs/{run.id}")}
    compared = evaluation.compare_runs(student.id, teacher.id)
    if compared.overall.difference is Difference.NOT_COMPARABLE:
        return known | {
            "no_cases": Missing(
                reason=compared.overall.detail,
                next_step="Test both with the same version of the test set.",
                screen_path=f"/evaluation/test-sets/{teacher.test_set_id}",
            )
        }
    enough = {part.name: part.enough_cases for part in student.slices}
    return known | {
        "test": TestUsed(
            id=student.test_set_id,
            name=evaluation.get_test_set(
                student.test_set_id, version=student.test_set_version
            ).name,
            version=student.test_set_version,
            included_blind=student.included_blind,
        ),
        "overall": Agreement(**_four(compared.overall)),
        "slices": [
            AgreementSlice(name=name, enough_cases=enough.get(name, False), **_four(pair))
            for name, pair in compared.slices.items()
        ],
    }


def _four(pair: PairedComparison) -> dict[str, int]:
    """The student is the subject of the comparison, and the teacher is the reference."""
    return {
        "cases": pair.cases,
        "both_right": pair.both_passed,
        "both_wrong": pair.both_failed,
        "only_student": pair.fixed,
        "only_teacher": pair.broken,
    }


def _finished(evaluation: Evaluation, run_id: str | None) -> EvaluationRun | None:
    if run_id is None:
        return None
    try:
        run = evaluation.get_run(run_id)
    except EvaluationError:
        return None  # It was deleted.
    return run if run.state is RunState.SUCCEEDED else None


def _student_name(run: DistilRun) -> str:
    if run.version_id:
        try:
            return registry.get(Registry).get(run.version_id).name
        except RegistryError:
            return "a deleted version"
    return "the student"


# --- By training step -----------------------------------------------------------------------------


def _by_step(run: DistilRun) -> dict[str, object]:
    if run.training_run_id is None:
        failed = run.state in (DistilState.FAILED, DistilState.CANCELLED)
        reason = (
            "This distillation ended before the student was trained."
            if failed
            else "The student is not trained yet."
        )
        return {"no_steps": Missing(reason=reason, screen_path=f"/distill/runs/{run.id}")}
    try:
        events = registry.get(Training).events(run.training_run_id)
    except TrainingError as problem:
        return {"no_steps": Missing(reason=str(problem), next_step=problem.next_step)}
    checks, kept = _checks(events), _result(events)
    is_on_policy = run.spec.distillation.is_on_policy
    steps = [
        LearningStep(step=at, likelihood=math.exp(-check.loss), is_result=at == kept)
        for at, check in checks
        # A loss that is not a number has no place on the axis. And when the teacher scores the
        # words of the student, the loss is the distance of the two models, and no likelihood.
        if check.loss is not None and not is_on_policy
    ]
    tokens = [
        TokenStep(step=at, same=same, is_result=at == kept)
        for at, check in checks
        if (same := getattr(check, SAME_TOKENS, None)) is not None
    ]
    rows = [event.validation_rows for event in events if isinstance(event, RowsEvent)]
    return {
        "steps": steps,
        "token_steps": tokens,
        "has_token_scores": bool(tokens),
        "held_back_rows": rows[0] if rows else None,
        "has_expert_rows": run.spec.distillation.experts is not None,
        "no_steps": None
        if steps or tokens
        else Missing(
            reason="The training has not checked the student against "
            f"{'questions' if is_on_policy else 'answers'} that it did not learn from.",
            next_step="Use more prompts next time. When only few are left, all of them "
            "are needed for the training.",
            screen_path=f"/training/runs/{run.training_run_id}",
        ),
    }


def _checks(events: Sequence[Event]) -> list[tuple[int, ValidationEvent]]:
    """The checks of the first stage, which learns from the teacher's answers. After a crash some
    steps come twice, and the later one counts."""
    found = {
        event.step: event
        for event in events
        if isinstance(event, ValidationEvent) and event.stage == _first_stage(events)
    }
    return sorted(found.items())


def _first_stage(events: Sequence[Event]) -> int | None:
    return min(
        (event.stage for event in events if isinstance(event, ValidationEvent)), default=None
    )


def _result(events: Sequence[Event]) -> int | None:
    """The step whose student was kept."""
    first = _first_stage(events)
    ends = [event for event in events if isinstance(event, StageEndEvent) and event.stage == first]
    return ends[-1].result_step if ends else None

"""What somebody chooses for a distillation, and the run file that it gives.

The screen and a program send the same choices, and both go through `build_spec`. So the same
choices always give the same file.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from nx_engine.contracts.catalogue import ModelEntry
from nx_engine.contracts.compute import LOCAL_TARGET_ID, Gpu, GpuVendor
from nx_engine.contracts.compute import Target as ComputeTarget
from nx_engine.contracts.compute import TargetKind as ComputeTargetKind
from nx_engine.contracts.datasets import DatasetVersion
from nx_engine.contracts.distill import (
    MAX_ANSWERS_PER_PROMPT,
    MAX_EXPERT_WEIGHT,
    ON_POLICY,
    WRITTEN_ANSWERS,
    AnswerChecks,
    BudgetChoice,
    CategoryTeacher,
    Distillation,
    DistillError,
    DistilSpec,
    ExpertRows,
    OnPolicy,
    OrdinaryRun,
    PromptChoice,
    TeacherChoice,
    load_distil_file,
)
from nx_engine.contracts.training import (
    Adapter,
    Checkpoints,
    FieldProblem,
    Precision,
    RunFileError,
    Settings,
    TargetKind,
    Validation,
    field_problems,
)
from nx_engine.core.types import Id

from .repair import FirstRun
from .sets import PromptSet


class Choices(BaseModel):
    """Base class. A field that is not known is refused, so a typing mistake cannot pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class DistilTeacherLine(Choices):
    """These categories get another teacher than everything else."""

    categories: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=200)], ...],
        Field(min_length=1, max_length=200),
    ]
    teacher_id: str


class DistilChoices(Choices):
    """A teacher, a student, prompts and a budget are enough. The rest has defaults."""

    project_id: Id
    line_id: Id
    teacher_id: str
    """It answers every prompt, except those of the categories in `teachers`."""
    teachers: Annotated[tuple[DistilTeacherLine, ...], Field(max_length=20)] | None = None
    """Teachers of single categories. None means one teacher for everything."""
    student_id: str
    prompt_set_id: Id
    budget: BudgetChoice
    method: Literal["written_answers", "on_policy"] | None = None
    """None means written answers. On-policy distillation leaves out every choice about the
    answers of the teacher, because it writes none."""
    on_policy: OnPolicy | None = None
    """How the two models are compared. None means the defaults."""
    name: Annotated[str, Field(min_length=1, max_length=100)] = "Distillation"
    use_prompts: Annotated[int, Field(ge=1)] | None = None
    """A sample of this size. None means all prompts of the set."""
    accept_part: bool = False
    """Start although the budget may cover only a part of the prompts. The run then stops and
    asks when the money for the teacher is used up."""

    answers_per_prompt: Annotated[int, Field(ge=1, le=MAX_ANSWERS_PER_PROMPT)] = 1
    longest_answer: Annotated[int, Field(ge=16, le=32_768)] = 1024
    temperature: Annotated[float, Field(ge=0, le=2)] | None = None
    """None means 0 for one answer, and 0.7 for several. With on-policy distillation it is the one
    of the student, and None means 1."""
    keep_reasoning: bool = False
    show_passages: bool = True
    minimum_gap: Annotated[float, Field(ge=0, le=100)] = 5.0
    """Points. The run stops after its first test when the teacher is not so much better."""

    expert_version_id: Id | None = None
    """A frozen dataset version with rows of experts, to learn from beside the answers."""
    every_expert_row: bool = False
    """Also rows that nobody wrote, edited or accepted in the app."""
    expert_weight: Annotated[int, Field(ge=1, le=MAX_EXPERT_WEIGHT)] = 1
    judge_id: str | None = None
    """The model that compares the answers with their passages. None compares only numbers, dates
    and names."""
    longer_than_experts: Annotated[float, Field(ge=1, le=100)] | None = 3.0
    """How many times as long as a long expert row an answer may be. None means no limit."""

    compare_with_ordinary: bool = True
    """Train the model a second time after the student, on answers that people wrote and without a
    teacher. The report then says whether a teacher was needed."""
    ordinary_version_id: Id | None = None
    """The frozen dataset version for that. None takes the one of the prompts or of the expert
    rows, when it has such answers."""

    test_general_skills: bool = True
    """Also test after the training whether the student lost general skills that it had before."""
    repairs_run_id: Id | None = None
    """Win back general skills that this earlier distillation cost. The student goes on from the
    version that came out of it, with the same adapter settings, and is compared with itself. So
    the choices about the adapter and about an ordinary fine-tune are not used."""

    adapter: Adapter = Adapter()
    precision: Precision = Precision()
    settings: Settings = Settings()
    validation: Validation = Validation()
    checkpoints: Checkpoints = Checkpoints()
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)] = 42
    target_id: str = "local"
    """Where the student trains: a target of `compute`. `local` is this computer."""
    override_reason: Annotated[str, Field(min_length=3, max_length=300)] | None = None
    """Starts it although the estimate says that the training does not fit."""

    @property
    def is_on_policy(self) -> bool:
        return self.method == ON_POLICY


SEVERAL_ANSWERS_TEMPERATURE = 0.7
"""With several answers to one prompt they have to differ (proposed)."""


def build_spec(
    choices: DistilChoices,
    *,
    teachers: Mapping[str, TeacherChoice],
    teacher_name: str,
    student: ModelEntry,
    prompts: PromptSet,
    target: ComputeTarget,
    experts: DatasetVersion | None = None,
    ordinary: OrdinaryRun | None = None,
    first: FirstRun | None = None,
) -> DistilSpec:
    """`teachers` has the one of every ID in the choices. Raises `RunFileError` when two choices
    do not go together."""
    if student.revision is None:
        raise DistillError(
            f"The catalogue has no fixed commit for {student.name}, so the run could not be "
            "repeated later.",
            code="distill.model_without_commit",
            next_step="Import the model again, or choose another student.",
        )
    use = min(choices.use_prompts or prompts.count, prompts.count)
    if first is not None:
        choices = choices.model_copy(update=_as_a_repair(first))
    try:
        distillation = Distillation(
            teacher=teachers[choices.teacher_id],
            teachers=tuple(
                CategoryTeacher(categories=line.categories, teacher=teachers[line.teacher_id])
                for line in choices.teachers or ()
            ),
            prompts=PromptChoice(set_id=prompts.id, digest=prompts.digest, use=use),
            budget=choices.budget,
            longest_answer=choices.longest_answer,
            minimum_gap=choices.minimum_gap,
            ordinary=ordinary,
            general_skills=choices.test_general_skills,
            repairs=None if first is None else first.repair,
            **(_on_policy(choices) if choices.is_on_policy else _written_answers(choices, experts)),
        )
    except ValidationError as error:
        raise RunFileError(
            [
                FieldProblem(f"distillation.{found.field}".rstrip("."), found.problem)
                for found in field_problems(error)
            ]
        ) from None
    return DistilSpec.build(
        distillation,
        name=f"{choices.name}: {student.name} from {teacher_name}"[:200],
        base_model={"id": student.id, "commit": student.revision},
        start_from=None
        if first is None or first.start_from is None
        else first.start_from.model_dump(mode="json"),
        adapter=choices.adapter.model_dump(mode="json"),
        precision=choices.precision.model_dump(mode="json"),
        settings=choices.settings.model_dump(mode="json"),
        validation=choices.validation.model_dump(mode="json"),
        checkpoints=choices.checkpoints.model_dump(mode="json"),
        seed=choices.seed,
        target=_target(target),
    )


def _as_a_repair(first: FirstRun) -> dict[str, Any]:
    """What nobody can choose for a repair."""
    return {
        "adapter": load_distil_file(first.row.run_file).run.adapter,
        "test_general_skills": True,
        "longer_than_experts": None,
    }


def _written_answers(choices: DistilChoices, experts: DatasetVersion | None) -> dict[str, Any]:
    temperature = choices.temperature
    if temperature is None:
        temperature = SEVERAL_ANSWERS_TEMPERATURE if choices.answers_per_prompt > 1 else 0.0
    return {
        "method": WRITTEN_ANSWERS,
        "answers_per_prompt": choices.answers_per_prompt,
        "temperature": temperature,
        "keep_reasoning": choices.keep_reasoning,
        "show_passages": choices.show_passages,
        "experts": None
        if experts is None
        else ExpertRows(
            version_id=experts.id,
            # A draft has no digest. The plan says that it cannot be used.
            digest=experts.digest or "0" * 64,
            every_row=choices.every_expert_row,
            weight=choices.expert_weight,
        ),
        "checks": AnswerChecks(
            judge_id=choices.judge_id, longer_than_experts=choices.longer_than_experts
        ),
    }


def _on_policy(choices: DistilChoices) -> dict[str, Any]:
    given = {} if choices.temperature is None else {"temperature": choices.temperature}
    return {"method": ON_POLICY, "on_policy": choices.on_policy or OnPolicy(), **given}


def _target(target: ComputeTarget) -> dict[str, str]:
    """What the run file says about the place. It has no names or addresses."""
    if target.kind is not ComputeTargetKind.LOCAL:
        return {"kind": TargetKind.SSH.value, "id": target.id}
    gpu = best_gpu(target)
    if gpu is None:
        return {"kind": TargetKind.LOCAL_CPU.value}
    apple = gpu.vendor is GpuVendor.APPLE
    return {"kind": (TargetKind.LOCAL_APPLE if apple else TargetKind.LOCAL_NVIDIA).value}


def target_id_of(spec: DistilSpec) -> str:
    """The target of `compute` that a run file means."""
    target = spec.run.target
    return target.id or LOCAL_TARGET_ID if target.kind is TargetKind.SSH else LOCAL_TARGET_ID


def best_gpu(target: ComputeTarget) -> Gpu | None:
    able = [gpu for gpu in target.gpus if gpu.can_train]
    return max(able, key=lambda gpu: gpu.memory_total_bytes or 0, default=None)

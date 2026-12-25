"""Turns what somebody chose into run files.

The screen sends its choices to the API, and a program can send the same ones. Both go through
`build_spec`, so the same choices always give the same run file (TRN-8).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

from nx_engine.contracts.catalogue import ModelEntry
from nx_engine.contracts.datasets import DatasetVersion, Split
from nx_engine.contracts.training import (
    Adapter,
    AdapterType,
    BaseModelRef,
    Checkpoints,
    DatasetRef,
    GraderRef,
    Method,
    Precision,
    Reinforcement,
    RunFileError,
    RunSpec,
    Settings,
    Stage,
    StartFrom,
    Target,
    ToolsRef,
    TrainingError,
    Validation,
    field_problems,
)
from nx_engine.core.types import Id

from .rules import Recommendation

MAX_CANDIDATES = 5


class Choices(BaseModel):
    """Base class. A field that is not known is refused, so a typing mistake cannot pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)


def _starts_here(method: Method | None) -> Method | None:
    if method is Method.DISTIL_ON_POLICY:
        raise ValueError(
            "on-policy distillation needs a teacher. Start it as a distillation, or from a run file"
        )
    return method


# Without the word `type`: the description of the API then still says `Method`, as scripts know it.
Chosen = Annotated[Method, AfterValidator(_starts_here)]


class StageChoice(Choices):
    method: Chosen = Method.SFT
    dataset_version_id: str
    settings: Settings | None = None
    """What is left out comes from the recommendation for this data, also a single setting."""
    grader: GraderRef | None = None
    """Reinforcement tuning: the graders, from a test that they passed (`POST /graders/tests`)."""
    reinforcement: Reinforcement | None = None
    """Reinforcement tuning: left out, the defaults."""
    tools: ToolsRef | None = None
    """Reinforcement tuning of a tool-using agent: simulated tools (`POST /tool-sets`)."""


class CandidateChoice(Choices):
    """One base model. What is left out comes from the launch."""

    model_id: str
    precision: Precision | None = None
    settings: tuple[Settings, ...] | None = None
    """One for each stage. What is left out comes from the launch."""
    override_reason: Annotated[str, Field(min_length=3, max_length=300)] | None = None
    """Starts this candidate although the estimate says that it does not fit."""


class Wish(Choices):
    """What a recommendation is asked for."""

    project_id: Id
    line_id: Id
    dataset_version_id: str | None = None
    """Conversations or plain text, for the first part."""
    preference_version_id: str | None = None
    """Pairs of answers, for the second part. Without a first part they are the only part."""
    method: Chosen | None = None
    """Of the first part. None: answers when the data has any, and else plain text."""
    preference_method: Chosen | None = None
    """Of the pairs. None: DPO after a first part or an adapter, and ORPO alone."""
    adapter_type: AdapterType | None = None
    """What is trained. None: a LoRA adapter."""
    model_ids: Annotated[list[str], Field(max_length=MAX_CANDIDATES)] = []
    target_id: str = "local"
    start_from: StartFrom | None = None
    """The adapter of an earlier run, to continue from it. Then the pairs alone are enough."""
    changed: dict[str, float | str] = {}
    """What the user has set already, as fields of the run file such as `adapter.rank`. The
    settings that depend on them follow."""


class LaunchChoices(Choices):
    """One to five candidates that train on the same data (TRN-1). Every setting that is left out
    comes from the recommendation for this data (TRN-3)."""

    project_id: Id
    line_id: Id
    name: Annotated[str, Field(min_length=1, max_length=100)]
    candidates: Annotated[
        tuple[CandidateChoice, ...], Field(min_length=1, max_length=MAX_CANDIDATES)
    ]
    stages: Annotated[tuple[StageChoice, ...], Field(min_length=1, max_length=4)]
    adapter: Adapter = Adapter()
    precision: Precision = Precision()
    validation: Validation = Validation()
    checkpoints: Checkpoints = Checkpoints()
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)] = 42
    target_id: str = "local"
    """A target of `compute`. `local` is this computer."""
    start_from: StartFrom | None = None
    """The adapter of an earlier run, to continue from it. Its rank, alpha and layers stay."""

    @model_validator(mode="after")
    def _candidates_fit(self) -> Self:
        seen = set()
        for number, candidate in enumerate(self.candidates):
            key = (candidate.model_id, candidate.precision or self.precision, candidate.settings)
            if key in seen:
                raise ValueError(
                    f"candidates[{number}] is the same as one before it. Change its settings, or "
                    "leave it out"
                )
            seen.add(key)
            if candidate.settings is not None and len(candidate.settings) != len(self.stages):
                raise ValueError(f"candidates[{number}].settings needs one entry for each stage")
        return self


def fill(choices: LaunchChoices, advice: Recommendation) -> LaunchChoices:
    """The same choices with a value for every setting. What was given stays as it is."""
    stages = []
    for number, stage in enumerate(choices.stages):
        # The recommendation has one for each stage, in the same order.
        base = advice.stages[min(number, len(advice.stages) - 1)]
        stages.append(stage.model_copy(update={"settings": _over(base, stage.settings)}))
    candidates = [
        one.model_copy(
            update={
                "settings": tuple(
                    _over(stage.settings or Settings(), own)
                    for stage, own in zip(stages, one.settings, strict=True)
                )
            }
        )
        if one.settings
        else one
        for one in choices.candidates
    ]
    return choices.model_copy(
        update={
            "stages": tuple(stages),
            "candidates": tuple(candidates),
            "adapter": _over(advice.adapter, choices.adapter),
            "precision": _over(advice.precision, choices.precision),
            "validation": _over(advice.validation, choices.validation),
        }
    )


def given(choices: LaunchChoices) -> dict[str, Any]:
    """What was set by hand, as fields of the run file. Other settings depend on some of them."""
    found: dict[str, Any] = {}
    parts: list[tuple[str, BaseModel | None]] = [("adapter.", choices.adapter)]
    parts += [(f"stages[{n}].settings.", stage.settings) for n, stage in enumerate(choices.stages)]
    for start, part in parts:
        if part is not None:
            found |= {f"{start}{name}": getattr(part, name) for name in part.model_fields_set}
    return found


def _over[Part: BaseModel](base: Part, own: Part | None) -> Part:
    """`base` with the values that were given in `own`."""
    if own is None:
        return base
    return base.model_copy(update={name: getattr(own, name) for name in own.model_fields_set})


def build_spec(
    choices: LaunchChoices,
    candidate: CandidateChoice,
    model: ModelEntry,
    versions: Sequence[DatasetVersion],
    target: Target,
) -> RunSpec:
    """The run file of one candidate. The same arguments always give the same file.

    Without validation rows nothing can stop a run early, so its run file does not promise it.
    """
    if model.revision is None:
        raise TrainingError(
            f"The catalogue has no fixed commit for {model.name}, so the run could not be "
            "repeated later.",
            code="training.model_without_commit",
            next_step="Import the model again, or choose another one.",
        )
    stages = []
    for number, (stage, version) in enumerate(zip(choices.stages, versions, strict=True)):
        if version.digest is None:
            raise TrainingError(
                f"“{version.dataset_name}, version {version.number}” is still a draft, so its "
                "rows can change.",
                code="training.dataset_not_frozen",
                next_step="Freeze the dataset version, then start the run.",
            )
        if stage.method is Method.GRPO and stage.grader is None:
            raise TrainingError(
                "Reinforcement tuning learns from graders, and none are chosen.",
                code="training.no_graders",
                next_step="Test the graders of a test set, then choose the test that they passed.",
            )
        own = candidate.settings[number] if candidate.settings else None
        settings = own or stage.settings or Settings()
        stages.append(
            _checked(
                Stage,
                f"stages[{number}]",
                method=stage.method,
                dataset=DatasetRef(version_id=version.id, digest=version.digest),
                settings=settings,
                grader=stage.grader,
                tools=stage.tools,
                reinforcement=stage.reinforcement
                or (Reinforcement() if stage.method is Method.GRPO else None),
            )
        )
    return _checked(
        RunSpec,
        "",
        name=f"{choices.name}: {model.name}"[:200],
        base_model=BaseModelRef(id=model.id, commit=model.revision),
        start_from=choices.start_from,
        adapter=choices.adapter,
        precision=candidate.precision or choices.precision,
        stages=tuple(stages),
        validation=choices.validation
        if any(version.rows_by_split.get(Split.VALIDATION) for version in versions)
        else choices.validation.model_copy(update={"early_stopping": False}),
        checkpoints=choices.checkpoints,
        seed=choices.seed,
        target=target,
    )


def _checked[M: BaseModel](model: type[M], place: str, **values: object) -> M:
    """Makes the part of the run file, or names the fields that are wrong."""
    try:
        return model(**values)
    except ValidationError as error:
        problems = [
            type(problem)(
                field=".".join(part for part in (place, problem.field) if part),
                problem=problem.problem,
            )
            for problem in field_problems(error)
        ]
        raise RunFileError(problems) from None

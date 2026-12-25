"""Turns what somebody chose into run files.

The screen sends its choices to the API, and a program can send the same ones. Both go through
`build_spec`, so the same choices always give the same run file (TRN-8).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from nx_engine.contracts.catalogue import ModelEntry
from nx_engine.contracts.datasets import DatasetVersion
from nx_engine.contracts.training import (
    Adapter,
    BaseModelRef,
    Checkpoints,
    DatasetRef,
    Method,
    Precision,
    RunFileError,
    RunSpec,
    Settings,
    Stage,
    StartFrom,
    Target,
    TrainingError,
    Validation,
    field_problems,
)
from nx_engine.core.types import Id

from .defaults import default_settings

MAX_CANDIDATES = 5


class Choices(BaseModel):
    """Base class. A field that is not known is refused, so a typing mistake cannot pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class StageChoice(Choices):
    method: Method = Method.SFT
    dataset_version_id: str
    settings: Settings | None = None
    """Left out, the defaults of the method apply."""


class CandidateChoice(Choices):
    """One base model. What is left out comes from the launch."""

    model_id: str
    precision: Precision | None = None
    settings: tuple[Settings, ...] | None = None
    """One for each stage."""
    override_reason: Annotated[str, Field(min_length=3, max_length=300)] | None = None
    """Starts this candidate although the estimate says that it does not fit."""


class LaunchChoices(Choices):
    """One to five candidates that train on the same data (TRN-1)."""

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
    """The adapter of an earlier run, to continue from it."""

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


def build_spec(
    choices: LaunchChoices,
    candidate: CandidateChoice,
    model: ModelEntry,
    versions: Sequence[DatasetVersion],
    target: Target,
) -> RunSpec:
    """The run file of one candidate. The same arguments always give the same file."""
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
        own = candidate.settings[number] if candidate.settings else None
        settings = own or stage.settings or default_settings(stage.method)
        stages.append(
            _checked(
                Stage,
                f"stages[{number}]",
                method=stage.method,
                dataset=DatasetRef(version_id=version.id, digest=version.digest),
                settings=settings,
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
        validation=choices.validation,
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

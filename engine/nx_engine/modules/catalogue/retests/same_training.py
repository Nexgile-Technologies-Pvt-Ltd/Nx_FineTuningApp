"""The training of the live version once more, with another base model."""

from __future__ import annotations

from pydantic import ValidationError

from nx_engine.contracts.registry import Version
from nx_engine.contracts.training import (
    BaseModelRef,
    RunNotFoundError,
    RunSpec,
    Stage,
    Training,
)

MOST_STAGES = 4


class NotRepeatableError(Exception):
    """Why nobody can train the same again without a person. The text says it."""


def stages_of(version: Version, training: Training) -> tuple[RunSpec, tuple[Stage, ...]]:
    """The run file of a version, and everything that it learned from, from the base model on.

    A version can go on from an earlier one. Its own file then names only the newest rows, and a
    new base model needs all of them.
    """
    try:
        newest = training.get_run(version.run_id).spec
        spec, stages = newest, newest.stages
        while spec.start_from is not None:
            spec = training.get_run(spec.start_from.run_id).spec
            stages = (*spec.stages, *stages)
            if len(stages) > MOST_STAGES:
                raise NotRepeatableError(
                    f"{version.name} was trained in more than {MOST_STAGES} steps, one after the "
                    "other. Start this training by hand, with one dataset that holds all rows."
                )
    except RunNotFoundError:
        raise NotRepeatableError(
            f"The training of {version.name} is not in this workspace, so nobody can do the same "
            "again."
        ) from None
    return newest, stages


def rows_of(stages: tuple[Stage, ...]) -> list[str]:
    """The dataset versions, each once."""
    return list(dict.fromkeys(stage.dataset.version_id for stage in stages))


def longest_limit(stages: tuple[Stage, ...]) -> int:
    return max(stage.settings.max_length for stage in stages)


def with_base(
    was: RunSpec, stages: tuple[Stage, ...], *, model_id: str, commit: str, limit: int, name: str
) -> RunSpec:
    """The same data and the same choices. Only what belongs to the old model changes: its name,
    the limit in tokens, and names of layers, which every kind of model calls differently."""

    def fitting(stage: Stage) -> Stage:
        settings = stage.settings
        wanted = max(settings.max_length, limit)
        return stage.model_copy(
            update={"settings": settings.model_copy(update={"max_length": wanted})}
        )

    new = was.model_copy(
        update={
            "name": name[:200],
            "base_model": BaseModelRef(id=model_id, commit=commit),
            "start_from": None,
            "adapter": was.adapter.model_copy(update={"target_modules": "all-linear"}),
            "stages": tuple(fitting(stage) for stage in stages),
        }
    )
    try:
        return RunSpec.model_validate(new.model_dump(by_alias=True))
    except ValidationError as error:
        raise NotRepeatableError(
            f"The same choices do not work with this model: {error.errors()[0]['msg']}."
        ) from error

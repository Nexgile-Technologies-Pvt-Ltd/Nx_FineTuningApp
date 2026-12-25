"""An adapter of an earlier run that a new run goes on from.

The run file names it by its run and its digest, never by a place on this computer. Its files are
copied into the folder of the new run, so that the new run does not depend on the old one.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from nx_engine.contracts.training import (
    Adapter,
    AdapterFormat,
    AdapterResult,
    RunFolder,
    RunSpec,
    StartFrom,
    TargetKind,
    TrainingError,
    file_digest,
)

FOLDER = "start"
"""In the folder of the new run."""
_NOTE = "nx_adapter.json"
WEIGHTS = {
    AdapterFormat.PEFT: "adapter_model.safetensors",
    AdapterFormat.MLX: "adapters.safetensors",
    AdapterFormat.MODEL: "model.safetensors",
    AdapterFormat.MLX_MODEL: "model.safetensors",
}


@dataclass(frozen=True, slots=True)
class StartAdapter:
    run_id: str
    run_name: str
    project_id: str
    line_id: str
    adapter: Adapter
    """Its rank, alpha and layers. They cannot change any more."""
    result: AdapterResult
    folder: Path

    @property
    def start_from(self) -> StartFrom:
        return StartFrom(run_id=self.run_id, adapter_digest=self.result.digest)


type FindStart = Callable[[StartFrom], StartAdapter]


def finished_adapters(
    folder: RunFolder, *, models: bool = True
) -> list[tuple[AdapterResult, Path]]:
    """Of each part that ended, the last one first. `models=False` leaves out whole models,
    because a run cannot go on from them."""
    found = []
    for note in sorted(folder.adapter.glob(f"stage-*/{_NOTE}"), reverse=True):
        try:
            result = AdapterResult.model_validate_json(note.read_bytes())
        except (OSError, ValidationError):
            continue
        if not models and result.format.is_whole_model:
            continue
        if (note.parent / WEIGHTS[result.format]).is_file():
            found.append((result, note.parent))
    return found


def require_adapter(start: StartAdapter) -> StartAdapter:
    """Raises when the result is a whole model. A run can go on only from an adapter."""
    if start.result.format.is_whole_model:
        raise TrainingError(
            f"“{start.run_name}” trained all weights, so its result is a whole model and no "
            "adapter. A run can go on only from an adapter.",
            code="training.start_from_whole_model",
            next_step="Choose a run that trained an adapter, or start without one.",
        )
    return start


def check_start(spec: RunSpec, start: StartAdapter, model_name: str, project_id: str) -> None:
    """Raises when this run cannot go on from the adapter."""
    result = require_adapter(start).result
    if start.project_id != project_id:
        raise TrainingError(
            "The adapter to start from belongs to another project.",
            code="training.adapter_of_another_project",
            next_step="Choose a run of this project.",
        )
    if result.base_model != spec.base_model:
        same = result.base_model.id == spec.base_model.id
        raise TrainingError(
            f"The adapter of “{start.run_name}” was trained on another version of {model_name}."
            if same
            else f"The adapter of “{start.run_name}” was trained on {result.base_model.id}, so it "
            f"does not fit {model_name}.",
            code="training.adapter_of_another_model",
            next_step="Choose the base model of the adapter, or start without an adapter.",
        )
    on_a_mac = spec.target.kind is TargetKind.LOCAL_APPLE
    if on_a_mac != (result.format is AdapterFormat.MLX):
        raise TrainingError(
            f"The adapter of “{start.run_name}” was not trained on a Mac, so a Mac cannot go on "
            "from it."
            if on_a_mac
            else f"The adapter of “{start.run_name}” was trained on a Mac, and only a Mac can go "
            "on from it.",
            code="training.adapter_of_another_system",
            next_step="Train on the same kind of computer as the first run.",
        )
    if _shape(spec.adapter) != _shape(start.adapter):
        raise TrainingError(
            f"The adapter of “{start.run_name}” has rank {start.adapter.rank} and alpha "
            f"{start.adapter.alpha}, and it keeps them.",
            code="training.adapter_keeps_its_shape",
            next_step="Leave rank, alpha and layers as they are, or start without an adapter.",
        )


def _shape(adapter: Adapter) -> tuple[object, ...]:
    return adapter.type, adapter.rank, adapter.alpha, adapter.target_modules


def bring(start: StartAdapter, folder: RunFolder) -> str:
    """Copies the adapter into the folder of the new run, and gives its place there."""
    target = folder.path / FOLDER
    weights = WEIGHTS[start.result.format]
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    try:
        for name in (weights, "adapter_config.json", _NOTE):
            shutil.copyfile(start.folder / name, target / name)
    except FileNotFoundError:
        raise _gone(start.run_name) from None
    if file_digest(target / weights) != start.result.digest:
        raise TrainingError(
            f"The adapter of “{start.run_name}” was changed or damaged after its run ended.",
            code="training.adapter_damaged",
            status=409,
            next_step="Repeat that run, and start from the new one.",
        )
    return FOLDER


def _gone(name: str) -> TrainingError:
    return TrainingError(
        f"The adapter of “{name}” is not on this computer any more.",
        code="training.adapter_not_found",
        status=404,
        next_step="Choose another run to start from.",
    )


def find(
    start_from: StartFrom,
    *,
    name: str,
    project_id: str,
    line_id: str,
    spec: RunSpec,
    folder: RunFolder,
) -> StartAdapter:
    """The adapter with this digest. A run with two parts has two of them."""
    for result, place in finished_adapters(folder):
        if result.digest == start_from.adapter_digest:
            return StartAdapter(
                run_id=start_from.run_id,
                run_name=name,
                project_id=project_id,
                line_id=line_id,
                adapter=spec.adapter,
                result=result,
                folder=place,
            )
    raise _gone(name)

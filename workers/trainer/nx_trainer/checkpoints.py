"""Checkpoints that can be trusted.

A checkpoint folder counts only when it holds `nx_checkpoint.json`. That file is written last
and names the digest of every other file, so a save that was cut off, or a file that was
damaged later, is found before anybody resumes from it.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from nx_engine.contracts.training import BaseModelRef, Environment, file_digest, write_atomic

SEAL = "nx_checkpoint.json"


class CheckpointState(BaseModel):
    """What the worker needs to go on, beside the files of the training software."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    schema_: str = Field(default="nx.checkpoint/v1", alias="schema")
    run_id: str
    run_file_digest: str
    base_model: BaseModelRef
    weights_bits: int
    adapter: Mapping[str, Any]
    """The `adapter` part of the run file. Rank and layers must be the same on a resume."""
    stage: int
    step: int
    tokens: int
    forward_tokens: int
    """Tokens that were only read and not learned from, in validation and by a reference."""
    tracker: Mapping[str, float | int | None]
    environment: Environment
    files: Mapping[str, str]


def folder_bytes(folder: Path) -> int:
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


def seal(folder: Path, **state: Any) -> CheckpointState:
    """Say that the folder is complete."""
    files = {
        path.relative_to(folder).as_posix(): file_digest(path)
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.name != SEAL
    }
    new = CheckpointState(files=files, **state)
    write_atomic(folder / SEAL, new.model_dump_json(by_alias=True, indent=2) + "\n")
    return new


def verify(folder: Path) -> CheckpointState | None:
    """None when the checkpoint is not complete or was damaged."""
    try:
        state = CheckpointState.model_validate_json((folder / SEAL).read_bytes())
        for name, digest in state.files.items():
            if file_digest(folder / name) != digest:
                return None
    except (OSError, ValidationError):
        return None
    return state


def step_of(folder: Path) -> int:
    number = folder.name.rpartition("-")[2]
    return int(number) if number.isdigit() else -1


def stage_folder(checkpoints: Path, stage: int) -> Path:
    return checkpoints / f"stage-{stage}"


def all_checkpoints(stage: Path) -> list[Path]:
    """The newest first."""
    if not stage.is_dir():
        return []
    found = [path for path in stage.iterdir() if path.is_dir() and step_of(path) >= 0]
    return sorted(found, key=step_of, reverse=True)


@dataclass(slots=True)
class Found:
    path: Path | None = None
    state: CheckpointState | None = None
    damaged: list[Path] = field(default_factory=list)
    """Newer ones that cannot be used."""


def newest_good(stage: Path) -> Found:
    """The checkpoint to resume from. Passes over damaged ones."""
    found = Found()
    for path in all_checkpoints(stage):
        state = verify(path)
        if state is not None:
            found.path, found.state = path, state
            break
        found.damaged.append(path)
    return found


def remove_unusable(stage: Path) -> None:
    """Delete folders of a save that never ended. A damaged one keeps its place, because its
    seal says that it was good once, and somebody may want to look at it."""
    for path in all_checkpoints(stage):
        if not (path / SEAL).exists():
            shutil.rmtree(path, ignore_errors=True)


def rotate(stage: Path, keep: int, best_step: int | None) -> None:
    """Keep the newest ones and the best one."""
    for path in all_checkpoints(stage)[keep:]:
        if step_of(path) != best_step:
            shutil.rmtree(path, ignore_errors=True)


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None

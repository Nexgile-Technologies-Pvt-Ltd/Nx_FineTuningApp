"""A fork: a new run that goes on from a checkpoint of another one, with some changed settings.

The checkpoint keeps the weights, the state of the optimiser, the chance numbers and the place
in the rows. So a setting can change when it only says how to go on. One that says what these
are cannot. docs/decisions/E14.4.md has the reasons.
"""

from __future__ import annotations

import json
import math
import re
import shutil
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nx_engine.contracts.security import FileDamagedError, WorkspaceFiles
from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    CheckpointEvent,
    Event,
    FieldProblem,
    RowsEvent,
    RunFileError,
    RunFolder,
    RunSpec,
    Settings,
    TrainingError,
    ValidationEvent,
    parse_run_spec,
    read_checkpoint,
)
from nx_engine.core.types import BigInt, ContractModel, UtcDatetime

from .locks import copy_folder, find_all, find_file

NEW_RUN = "Start a new run with these settings. It begins from the first step."
_STAGE = re.compile(r"stages\[(\d+)\]\.?(.*)")
_NAME = re.compile(r"[A-Za-z_]\w*|\[\d+\]", re.ASCII)

_GOING_ON = frozenset(
    {
        "epochs",
        "max_steps",
        "learning_rate",
        "scheduler",
        "warmup_ratio",
        "weight_decay",
        "max_grad_norm",
        "gradient_checkpointing",
        "beta",
    }
)
"""Settings of a stage that only say how to go on."""


class KeptCheckpoint(ContractModel):
    """A checkpoint that is still in the folder of its run."""

    stage: int
    step: int
    bytes: BigInt
    saved_at: UtcDatetime
    validation_loss: float | None
    best: bool
    """It has the lowest validation loss of its stage."""


def checkpoint_folder(folder: RunFolder, stage: int, step: int) -> Path:
    return folder.checkpoints / f"stage-{stage}" / f"checkpoint-{step}"


def kept_checkpoints(folder: RunFolder, events: Sequence[Event]) -> list[KeptCheckpoint]:
    """The newest first. Whether the files are undamaged is looked at when somebody forks."""
    losses = {
        (event.stage, event.step): event.loss
        for event in events
        if isinstance(event, ValidationEvent) and event.loss is not None
    }
    best = {
        stage: min((loss, step) for (at, step), loss in losses.items() if at == stage)[1]
        for stage in {stage for stage, _ in losses}
    }
    # A run that ended has locked its files, which changes their times and sizes a little.
    saved = {
        (event.stage, event.step): event for event in events if isinstance(event, CheckpointEvent)
    }
    found = []
    for seal in find_all(folder.checkpoints, f"stage-*/checkpoint-*/{CHECKPOINT_FILE}"):
        stage, step = (part.rpartition("-")[2] for part in seal.parts[-3:-1])
        if not stage.isdigit() or not step.isdigit():
            continue
        try:
            place = int(stage), int(step)
            event = saved.get(place)
            found.append(
                KeptCheckpoint(
                    stage=place[0],
                    step=place[1],
                    bytes=event.bytes
                    if event
                    else sum(f.stat().st_size for f in seal.parent.rglob("*") if f.is_file()),
                    saved_at=event.at if event else _modified(seal),
                    validation_loss=losses.get(place),
                    best=best.get(place[0]) == place[1],
                )
            )
        except FileNotFoundError:
            continue  # A running worker made room for a newer one.
    return sorted(found, key=lambda one: (one.stage, one.step), reverse=True)


def with_changes(spec: RunSpec, changes: Mapping[str, Any]) -> RunSpec:
    """`changes` maps fields as they are written in a run file, such as
    `stages[0].settings.epochs`, to their new values."""
    data = spec.model_dump(mode="json", by_alias=True)
    for field, value in changes.items():
        place: Any = data
        *steps, last = [name.strip("[]") for name in _NAME.findall(field)] or [""]
        try:
            for name in steps:
                place = place[int(name) if isinstance(place, list) else name]
            place[last]  # A new name would be a field that a run file does not have.
        except (KeyError, IndexError, ValueError, TypeError):
            raise RunFileError([FieldProblem(field, "a run file has no such field")]) from None
        place[last] = value
    return parse_run_spec(json.loads(json.dumps(data)))


def _flat(value: Any, field: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, Mapping):
        for name, item in value.items():
            yield from _flat(item, f"{field}.{name}" if field else str(name))
    elif isinstance(value, list) and any(isinstance(item, Mapping) for item in value):
        for number, item in enumerate(value):
            yield from _flat(item, f"{field}[{number}]")
    else:
        yield field, value


def changed_fields(old: RunSpec, new: RunSpec) -> dict[str, tuple[Any, Any]]:
    """Every field that is not the same, with its old and its new value."""
    then = dict(_flat(old.model_dump(mode="json", by_alias=True)))
    now = dict(_flat(new.model_dump(mode="json", by_alias=True)))
    return {
        field: (then.get(field), now.get(field))
        for field in [*then, *(name for name in now if name not in then)]
        if then.get(field) != now.get(field)
    }


def _why_not(field: str, stage: int) -> str | None:
    """None when a fork at this stage can change the field."""
    rows = "the checkpoint is in the middle of the rows. Some would be seen twice, and others never"
    if match := _STAGE.fullmatch(field):
        number, rest = int(match[1]), match[2]
        if number > stage:
            return None
        if number < stage:
            return f"stage {number + 1} is finished in this checkpoint"
        if rest.removeprefix("settings.") in _GOING_ON:
            return None
        return "the checkpoint belongs to this method" if rest == "method" else rows
    if field in ("name", "adapter.dropout") or field.startswith(("validation.", "checkpoints.")):
        return None
    if field == "seed":
        return rows
    if field.startswith("target."):
        return "a fork runs where its checkpoint is"
    return "the weights in the checkpoint were made with the old value"


def require_fit(changes: Mapping[str, tuple[Any, Any]], stage: int) -> None:
    """Refuses changes that the checkpoint cannot follow."""
    problems = [
        f"{field} cannot change from {_text(old)} to {_text(new)}, because {reason}."
        for field, (old, new) in changes.items()
        if (reason := _why_not(field, stage))
    ]
    if problems:
        raise TrainingError(
            " ".join(problems), code="training.fork_does_not_fit", next_step=NEW_RUN
        )


def _text(value: Any) -> str:
    return "nothing" if value is None else str(value)


def steps_of(settings: Settings, rows: int) -> int:
    """How many steps a stage has. The worker calculates it in the same way."""
    batches = math.ceil(rows / settings.batch_size)
    total = math.ceil(settings.epochs * max(1, math.ceil(batches / settings.gradient_accumulation)))
    return total if settings.max_steps is None else min(total, settings.max_steps)


def require_steps_left(spec: RunSpec, stage: int, step: int, events: Sequence[Event]) -> None:
    """A stage that is over at this step would train nothing, and look finished."""
    rows = [event for event in events if isinstance(event, RowsEvent) and event.stage == stage]
    if not rows:
        return
    total = steps_of(spec.stages[stage].settings, rows[-1].train_rows)
    if total <= step:
        raise TrainingError(
            f"With these settings, stage {stage + 1} ends at step {total}, and this checkpoint is "
            f"of step {step}. Nothing would be left to train.",
            code="training.fork_has_no_steps",
            next_step="Set more epochs, or choose an older checkpoint.",
        )


def _modified(seal: Path) -> datetime:
    found = find_file(seal)
    if found is None:
        raise FileNotFoundError(seal)
    return datetime.fromtimestamp(found.stat().st_mtime, UTC)


def copy_checkpoint(
    parent: RunFolder, folder: RunFolder, stage: int, step: int, files: WorkspaceFiles
) -> str:
    """Puts the checkpoint, and the results of the stages before it, into the folder of the new
    run. The worker finds it there and goes on, as after a pause. Gives its place. The copies
    are readable for the worker, also when the parent has locked its files."""
    source, target = (checkpoint_folder(one, stage, step) for one in (parent, folder))
    pairs = [(source, target)]
    pairs += [(parent.adapter / f"stage-{n}", folder.adapter / f"stage-{n}") for n in range(stage)]
    needed = sum(f.stat().st_size for one, _ in pairs for f in one.rglob("*") if f.is_file())
    folder.path.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder.path).free < needed:
        raise TrainingError(
            f"The copy of the checkpoint needs {needed // 1024**2 + 1} MB, and the disk of the "
            "workspace has less.",
            code="training.disk_full",
            status=507,
            next_step="Free some space, then fork the run again.",
        )
    try:
        for one, other in pairs:
            copy_folder(files, one, other)
    except FileDamagedError:
        state = None
    else:
        state = read_checkpoint(target)
    if state is None:
        raise TrainingError(
            f"The checkpoint of step {step} is damaged, so no run can go on from it.",
            code="training.checkpoint_damaged",
            status=409,
            next_step="Fork the run from another checkpoint.",
        )
    return target.relative_to(folder.path).as_posix()

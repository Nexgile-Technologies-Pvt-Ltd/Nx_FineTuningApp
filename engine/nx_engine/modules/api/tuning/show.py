"""Shows a job, its events and its checkpoints in the shape that the official client reads."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any, Final, Literal

from nx_engine.contracts.training import (
    CheckpointEvent,
    EndEvent,
    Event,
    PhaseEvent,
    PhaseName,
    Run,
    RunNotFoundError,
    RunState,
    StepEvent,
    Training,
    ValidationEvent,
    WarningEvent,
)
from nx_engine.core import registry

from ..models import TuningFileRow, TuningJobRow
from .jobs import TuningStep, settings_asked
from .wire import (
    NewTuningJob,
    TuningCheckpoint,
    TuningEvent,
    TuningFile,
    TuningJob,
    TuningJobError,
    seconds,
)

DEFAULT_SEED: Final = 42

_WHILE_TRAINING: Final[dict[RunState, Literal["queued", "running", "paused"]]] = {
    RunState.QUEUED: "queued",
    RunState.RUNNING: "running",
    RunState.PAUSED: "paused",
    # The new version is being signed.
    RunState.SUCCEEDED: "running",
    RunState.FAILED: "running",
    RunState.CANCELLED: "running",
}
_PHASES: Final = {
    PhaseName.CHECKING: "The graphics card and the files are checked.",
    PhaseName.LOADING_MODEL: "The base model is loaded.",
    PhaseName.READING_ROWS: "The rows are read.",
    PhaseName.TRAINING: "The training begins.",
    PhaseName.SAVING: "The result is saved.",
}


def file_view(row: TuningFileRow) -> TuningFile:
    return TuningFile(
        id=row.id,
        bytes=row.size_bytes,
        created_at=int(row.created_at.timestamp()),
        filename=row.name,
        expires_at=int(row.ends_at.timestamp()),
    )


def job_view(row: TuningJobRow) -> TuningJob:
    order = NewTuningJob.model_validate(row.asked)
    run = _run_of(row)
    asked = settings_asked(order).model_dump()
    if run:
        used = run.spec.stages[0].settings
        asked |= {
            "n_epochs": int(used.epochs) if used.epochs == int(used.epochs) else used.epochs,
            "batch_size": used.batch_size * used.gradient_accumulation,
        }
        if used.beta is not None:
            asked["beta"] = used.beta
    kind = order.method.type if order.method else "supervised"
    record = registry.get(Training).record(run.id) if run and run.ended_at else None
    return TuningJob(
        id=row.id,
        model=order.model,
        created_at=int(row.created_at.timestamp()),
        finished_at=seconds(row.ended_at),
        fine_tuned_model=row.work.get("version_id"),
        organization_id=row.project_id,
        status=_status(row, run),
        training_file=order.training_file,
        validation_file=order.validation_file,
        trained_tokens=record.tokens if record else None,
        hyperparameters=asked,
        method={"type": kind, kind: {"hyperparameters": asked}},
        seed=run.spec.seed if run else DEFAULT_SEED if order.seed is None else order.seed,
        estimated_finish=_finish(run),
        metadata=order.metadata,
        error=TuningJobError(**row.error) if row.error else None,
    )


def _run_of(row: TuningJobRow) -> Run | None:
    if run_id := row.work.get("run_id"):
        try:
            return registry.get(Training).get_run(run_id)
        except RunNotFoundError:
            return None
    return None


def _status(row: TuningJobRow, run: Run | None) -> Any:
    step = TuningStep(row.step)
    if step is TuningStep.DATA:
        return "validating_files"
    if step is TuningStep.TRAINING and run:
        return _WHILE_TRAINING[run.state]
    return "queued" if step in (TuningStep.CHECK, TuningStep.START) else step.value


def _events_of(run: Run | None) -> Sequence[Event]:
    return registry.get(Training).events(run.id) if run else ()


def _finish(run: Run | None) -> int | None:
    if run is None or run.state is not RunState.RUNNING:
        return None
    for event in reversed(_events_of(run)):
        if isinstance(event, StepEvent):
            left = event.time_left_s
            return None if left is None else seconds(event.at + timedelta(seconds=left))
    return None


def events_of(row: TuningJobRow) -> Sequence[TuningEvent]:
    """The newest first: what the app did with the job, and what the training wrote."""
    short = row.id[-12:]
    found = [
        TuningEvent(
            id=f"ftevent-{short}-a{said['number']:05}",
            created_at=said["at"],
            level=said["level"],
            message=said["message"],
        )
        for said in row.said
    ]
    for event in _events_of(_run_of(row)):
        if words := _words(event):
            level, message, data = words
            found.append(
                TuningEvent(
                    id=f"ftevent-{short}-b{event.seq:09}",
                    created_at=int(event.at.timestamp()),
                    level=level,
                    message=message,
                    type="metrics" if data else "message",
                    data=data,
                )
            )
    # `sorted` keeps the order of what happened in the same second.
    return sorted(found, key=lambda it: it.created_at)[::-1]


def _words(
    event: Event,
) -> tuple[Literal["info", "warn", "error"], str, dict[str, Any] | None] | None:
    match event:
        case PhaseEvent():
            return "info", _PHASES[event.phase], None
        case StepEvent():
            loss = "not a number" if event.loss is None else f"{event.loss:.4f}"
            return (
                "info",
                f"Step {event.step}/{event.total_steps}: training loss={loss}",
                {
                    "step": event.step,
                    "total_steps": event.total_steps,
                    "train_loss": event.loss,
                    "learning_rate": event.learning_rate,
                },
            )
        case ValidationEvent():
            loss = "not a number" if event.loss is None else f"{event.loss:.4f}"
            return (
                "info",
                f"Step {event.step}: validation loss={loss}",
                {"step": event.step, "valid_loss": event.loss},
            )
        case CheckpointEvent():
            return "info", f"Checkpoint after step {event.step} was saved.", None
        case WarningEvent():
            return "warn", f"{event.message} {event.next_step or ''}".strip(), None
        case EndEvent():
            level: Literal["info", "error"] = "error" if event.state == "failed" else "info"
            return level, f"{event.message} {event.next_step or ''}".strip(), None
        case _:
            return None


def checkpoints_of(row: TuningJobRow) -> Sequence[TuningCheckpoint]:
    """The newest first, each with the loss at its step."""
    run = _run_of(row)
    losses: dict[int, dict[str, int | float]] = {}
    # The same step can be saved twice, as the best one and at the end.
    saved: dict[int, CheckpointEvent] = {}
    for event in _events_of(run):
        if isinstance(event, StepEvent | ValidationEvent) and event.loss is not None:
            name = "train_loss" if isinstance(event, StepEvent) else "valid_loss"
            losses.setdefault(event.step, {})[name] = event.loss
        elif isinstance(event, CheckpointEvent):
            saved[event.step] = event
    return [
        TuningCheckpoint(
            id=f"ftckpt-{row.id[-12:]}-{step:07}",
            created_at=int(saved[step].at.timestamp()),
            fine_tuned_model_checkpoint=f"{row.work['run_id']}:step-{step}",
            fine_tuning_job_id=row.id,
            step_number=step,
            metrics={"step": step, **losses.get(step, {})},
        )
        for step in sorted(saved, reverse=True)
    ]

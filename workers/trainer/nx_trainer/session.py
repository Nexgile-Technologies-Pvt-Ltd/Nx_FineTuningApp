"""One worker process, from the run folder to the exit code. The same for TRL and for MLX.

The parts that need a training library are in a `Backend`.
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from nx_engine.contracts.training import (
    AdapterResult,
    CheckpointState,
    ComputeFormat,
    ControlCommand,
    DeviceInfo,
    EndEvent,
    EndState,
    Environment,
    EventReader,
    EventWriter,
    ExitCode,
    PhaseEvent,
    PhaseName,
    RunFolder,
    RunInputs,
    RunRecord,
    RunSpec,
    StageEndEvent,
    StageOutcome,
    StartEvent,
    StepEvent,
    TrainingError,
    WarningEvent,
    compare_environments,
    load_run_file,
    read_control,
    read_record,
    write_atomic,
)

from nx_trainer.checkpoints import Found, newest_good, remove_unusable, stage_folder
from nx_trainer.environment import compute_estimate, environment
from nx_trainer.failures import RunPaused, WorkerFailure, is_disk_full, wanted_file

STAGE_DONE = "nx_adapter.json"
"""In the folder of an adapter. Written last, so its presence means that the stage is done."""


@dataclass(frozen=True, slots=True)
class Result:
    """The end of a run that worked."""

    code: str
    message: str
    stage: int
    step: int
    best_step: int | None
    adapter: AdapterResult


class Backend(Protocol):
    name: str
    """Name and version, such as `nx_trainer 0.1.0`."""

    def devices(self) -> tuple[DeviceInfo, ...]: ...

    def choose_format(self, spec: RunSpec) -> tuple[ComputeFormat, str | None]:
        """The number format to use, and a sentence when it is not the one that was asked for."""
        ...

    def train(self, session: Session) -> Result: ...


class Session:
    """What a backend needs to know, and how it talks."""

    def __init__(
        self,
        spec: RunSpec,
        inputs: RunInputs,
        folder: RunFolder,
        model_dir: Path,
        writer: EventWriter,
        compute: ComputeFormat,
        environment: Environment,
        tokens: int,
    ) -> None:
        self.spec = spec
        self.inputs = inputs
        self.folder = folder
        self.model_dir = model_dir
        self.compute = compute
        self.environment = environment
        self.tokens = tokens
        """Tokens that were trained on, in the whole run."""
        self.forward_tokens = 0
        self.teacher_dirs: tuple[Path, ...] = ()
        self.teacher_seconds = 0.0
        """The part of the working time in which a teacher read answers, in the whole run."""
        self.teacher_tokens = 0
        self.teacher_parameters = 0
        self.parameters = 0
        """Of the base model. The backend sets it after loading."""
        self.stage = 0
        self.step = 0
        self.best_step: int | None = None
        self.software_changed = False
        """The app, a package or the GPU is another one than when the checkpoint was written."""
        self.outcomes: dict[int, StageOutcome] = {}
        """Of the stages that have a result, also from before a pause."""
        self.out_of_time = False
        """The run stopped because of `RunInputs.max_seconds`."""
        self._writer = writer
        self._cancelled = False

    def event(self, event_class: type, **values: Any) -> None:
        self._writer.write(event_class, **values)

    @property
    def seconds_left(self) -> float:
        """Until the time limit of this run. Without a limit there is no end."""
        most = self.inputs.max_seconds
        return math.inf if most is None else most - self._writer.elapsed_s

    def stage_end(self, outcome: StageOutcome) -> None:
        self.outcomes[outcome.stage] = outcome
        self.event(StageEndEvent, **outcome.model_dump())

    def phase(self, phase: PhaseName, stage: int | None = None) -> None:
        self.event(PhaseEvent, phase=phase, stage=stage)

    def warn(
        self,
        code: str,
        message: str,
        next_step: str | None = None,
        *,
        stage: int | None = None,
        step: int | None = None,
    ) -> None:
        self.event(
            WarningEvent, code=code, message=message, next_step=next_step, stage=stage, step=step
        )

    @property
    def command(self) -> ControlCommand | None:
        return read_control(self.folder)

    def stop_if_told(self) -> None:
        """For the time before the first step, when there is nothing to save yet."""
        command = self.command
        if command is ControlCommand.CANCEL:
            raise RunCancelled
        if command is ControlCommand.PAUSE:
            raise RunPaused("pause", "The run was paused before its first step.")

    def stage_checkpoints(self, stage: int) -> Path:
        return stage_folder(self.folder.checkpoints, stage)

    def teacher_folder(self, stage: int) -> Path:
        """The files of the teacher of a stage."""
        named = self.spec.teachers
        teacher = self.spec.stages[stage].teacher
        assert teacher is not None
        if len(named) != len(self.teacher_dirs):
            raise WorkerFailure(
                "teacher_missing",
                f"The run file names {len(named)} teachers, and the files of "
                f"{len(self.teacher_dirs)} are here.",
                "Start the run again, so that it is prepared again.",
            )
        return self.teacher_dirs[named.index(teacher.model)]

    def adapter_folder(self, stage: int) -> Path:
        return self.folder.adapter / f"stage-{stage}"

    def is_done(self, stage: int) -> bool:
        return (self.adapter_folder(stage) / STAGE_DONE).is_file()

    def relative(self, path: Path) -> str:
        return path.relative_to(self.folder.path).as_posix()

    def newest_checkpoint(self, stage: int) -> Found:
        """Refuses one that was made with choices that a checkpoint cannot leave."""
        found = newest_good(self.stage_checkpoints(stage))
        start = self.inputs.start_checkpoint
        if found.state:
            self._check_fit(found.state)
        elif start and self.folder.resolve(start).parent == self.stage_checkpoints(stage):
            raise WorkerFailure(
                "fork_checkpoint_missing",
                "The checkpoint that this run should go on from is damaged or gone.",
                "Fork the first run again, from this checkpoint or from an older one.",
            )
        return found

    def _check_fit(self, state: CheckpointState) -> None:
        """The app looks at this before it makes a fork. Here nobody can pass it by."""
        spec = self.spec
        adapter = spec.adapter.model_dump(mode="json")
        fixed = ("type", "rank", "alpha", "target_modules")
        wrong = [
            f"{name.replace('_', ' ')} {state.adapter.get(name)} and not {adapter[name]}"
            for name in fixed
            if state.adapter.get(name) != adapter[name]
        ]
        if state.weights_bits != spec.precision.weights_bits:
            wrong.append(f"base weights in {state.weights_bits} bits")
        if state.base_model != spec.base_model:
            wrong.append(f"the base model {state.base_model.id}")
        if wrong:
            raise WorkerFailure(
                "checkpoint_does_not_fit",
                f"The checkpoint of step {state.step} has {', '.join(wrong)}, so this run cannot "
                "go on from it.",
                "Keep these settings, or start a new run without the checkpoint.",
            )

    def find_checkpoint(self, stage: int) -> Found:
        """Where to resume. Says so when a newer checkpoint cannot be used."""
        remove_unusable(self.stage_checkpoints(stage))
        found = self.newest_checkpoint(stage)
        for path in found.damaged:
            instead = (
                f"The run goes on from {found.path.name}."
                if found.path
                else "There is no older one, so this stage starts again."
            )
            self.warn(
                "checkpoint_damaged",
                f"{path.name} is damaged and cannot be used. {instead}",
                stage=stage,
            )
        return found


class RunCancelled(Exception):
    pass


OUT_OF_TIME = "time_limit"
"""The code of a run or a part that ended because of its time limit."""


class Deadline:
    """Ends this process when the time of the run is up, whatever it is doing.

    A run stops by itself a little earlier, with a result. This is for what cannot be planned,
    such as a model that takes very long to load. The limit is a promise about money.
    """

    def __init__(self, writer: EventWriter, max_seconds: float | None) -> None:
        self.session: Session | None = None
        """Set as soon as there is one."""
        self._writer = writer
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        if max_seconds is not None:
            left = max(0.0, max_seconds - writer.elapsed_s)
            self._timer = threading.Timer(left, self._end_now)
            self._timer.daemon = True
            self._timer.start()

    def lift(self) -> None:
        """The run has ended by itself. If the time is up at this very moment, this waits for
        the end of the process."""
        self._lock.acquire()
        if self._timer:
            self._timer.cancel()

    def _end_now(self) -> None:
        if not self._lock.acquire(blocking=False):
            return
        session = self.session
        self._writer.write(
            EndEvent,
            state=EndState.FAILED,
            code=OUT_OF_TIME,
            message="The time for this run was up before it could stop by itself.",
            next_step="Give it more time, or make the run shorter.",
            stage=session.stage if session else None,
            step=session.step if session else None,
            best_step=session.best_step if session else None,
            adapter=_finished_adapter(session),
        )
        os._exit(ExitCode.FAILED)


def run_worker(
    run_dir: Path,
    model_dir: Path,
    make_backend: Callable[[], Backend],
    *,
    teacher_dirs: Sequence[Path] = (),
    clock: Callable[[], float] = time.monotonic,
    make_script_backend: Callable[[RunSpec], Backend] | None = None,
) -> int:
    """Runs until the end, and always leaves an `end` event and a record, unless the process
    is killed. A run file with a custom script (TRN-16) gets `make_script_backend` instead of
    `make_backend`, which tests replace."""
    folder = RunFolder(run_dir)
    before = EventReader(folder.events).read()
    writer = EventWriter(
        folder.events, clock=clock, elapsed_before=before[-1].elapsed_s if before else 0.0
    )
    session: Session | None = None
    environment_then: Environment | None = None
    started_at = before[0].at if before else datetime.now(UTC)
    state, code, message, next_step = EndState.FAILED, "unexpected", "", None
    result: Result | None = None
    deadline: Deadline | None = None
    try:
        spec, inputs = _read_folder(folder)
        writer.mark_sample(inputs.sample)
        deadline = Deadline(writer, inputs.max_seconds)
        old_record = read_record(folder)
        if spec.script is not None:
            backend = (make_script_backend or _script_backend)(spec)
        else:
            backend = make_backend()
        devices = backend.devices()
        compute, changed = backend.choose_format(spec)
        now = environment(inputs.code_version, inputs.container_digest, devices)
        tokens = max((e.tokens for e in before if isinstance(e, StepEvent)), default=0)
        session = Session(spec, inputs, folder, model_dir, writer, compute, now, tokens)
        session.teacher_dirs = tuple(teacher_dirs)
        session.teacher_seconds = max(
            (e.teacher_seconds or 0.0 for e in before if isinstance(e, StepEvent)), default=0.0
        )
        session.outcomes = {
            event.stage: StageOutcome.model_validate(event.model_dump())
            for event in before
            if isinstance(event, StageEndEvent) and session.is_done(event.stage)
        }
        resume_stage, found = _resume_point(session)
        environment_then = (
            found.state.environment
            if found.state
            else old_record.environment
            if old_record
            else None
        )
        session.event(
            StartEvent,
            run_id=inputs.run_id,
            worker=backend.name,
            devices=devices,
            weights_bits=spec.precision.weights_bits,
            compute=compute,
            resumed_from_step=found.state.step if found.state else None,
            environment=now,
        )
        deadline.session = session
        session.phase(PhaseName.CHECKING)
        if changed:
            session.warn("other_number_format", changed)
        if environment_then:
            session.software_changed = _warn_about_changes(session, environment_then, now)
        session.stage = resume_stage
        result = backend.train(session)
        state, code, message = EndState.SUCCEEDED, result.code, result.message
    except RunCancelled:
        state, code, message = EndState.CANCELLED, "cancel", "The run was cancelled."
    except RunPaused as pause:
        state, code, message, next_step = (
            EndState.PAUSED,
            pause.code,
            pause.message,
            pause.next_step,
        )
    except WorkerFailure as failure:
        code, message, next_step = failure.code, failure.message, failure.next_step
    except TrainingError as error:
        code = error.code.removeprefix("training.")
        message, next_step = error.detail, error.next_step
    except Exception as error:
        traceback.print_exc()
        if is_disk_full(error):
            code, message = "disk_full", "The disk is full."
            next_step = "Free some space, then resume the run from its last checkpoint."
        elif (wanted := wanted_file(error)) is not None:
            code = "download_wanted"
            message = (
                f"A library wanted to download {wanted}. This app downloads nothing by itself "
                "while it trains."
            )
            next_step = "Add this file to the bundle or the add-on pack of the app."
        else:
            first_line = str(error).strip().splitlines()[0][:200] if str(error).strip() else ""
            message = f"The training software stopped with {type(error).__name__}: {first_line}"
            next_step = (
                "Look at the log of the run. If it happens again, send a diagnostics file to "
                "support."
            )
    if deadline:
        deadline.lift()
    stage = session.stage if session else None
    step = session.step if session else None
    best = result.best_step if result else session.best_step if session else None
    if session is not None:
        record = _record(
            session, writer, started_at, state, code, message, result, environment_then
        )
        _write_record(folder, record, result)
    writer.write(
        EndEvent,
        state=state,
        code=code,
        message=message,
        next_step=next_step,
        stage=stage,
        step=step,
        best_step=best,
        adapter=result.adapter.path if result else _finished_adapter(session),
    )
    writer.close()
    return {
        EndState.SUCCEEDED: ExitCode.SUCCEEDED,
        EndState.PAUSED: ExitCode.PAUSED,
        EndState.CANCELLED: ExitCode.CANCELLED,
        EndState.FAILED: ExitCode.FAILED,
    }[state]


def _script_backend(spec: RunSpec) -> Backend:
    # Imported here, because it imports this module.
    from nx_trainer.script.backend import ScriptBackend

    assert spec.script is not None
    return ScriptBackend(spec.script.gpus)


def _read_folder(folder: RunFolder) -> tuple[RunSpec, RunInputs]:
    try:
        spec = load_run_file(folder.run_file)
        inputs = RunInputs.model_validate_json(folder.inputs.read_bytes())
    except (OSError, ValueError) as error:
        raise WorkerFailure(
            "run_folder_incomplete",
            f"The run folder is not complete: {type(error).__name__}.",
            "Start the run again, so that its folder is prepared again.",
        ) from None
    if inputs.run_file_digest != spec.digest or len(inputs.stages) != len(spec.stages):
        raise WorkerFailure(
            "run_file_changed",
            "The run file was changed after the run was prepared.",
            "Start a new run with the changed settings, or fork this one.",
        )
    return spec, inputs


def _resume_point(session: Session) -> tuple[int, Found]:
    """The stage to work on, and its checkpoint if there is one."""
    for stage in range(len(session.spec.stages)):
        if not session.is_done(stage):
            return stage, session.newest_checkpoint(stage)
    return len(session.spec.stages) - 1, Found()


def _warn_about_changes(session: Session, then: Environment, now: Environment) -> bool:
    changes = compare_environments(then, now)
    if changes:
        listed = "; ".join(f"{c.name}: {c.then}, now {c.now}" for c in changes[:5])
        more = f"; and {len(changes) - 5} more" if len(changes) > 5 else ""
        session.warn(
            "environment_changed",
            f"Something changed since the last part of this run, so the numbers can differ a "
            f"little. {listed}{more}.",
        )
    return bool(changes)


def _finished_adapter(session: Session | None) -> str | None:
    """When a later stage fails, the adapter of the stage before it can still be used."""
    if session is None:
        return None
    for stage in range(session.stage, -1, -1):
        if session.is_done(stage):
            return session.relative(session.adapter_folder(stage))
    return None


def _record(
    session: Session,
    writer: EventWriter,
    started_at: datetime,
    state: EndState,
    code: str,
    message: str,
    result: Result | None,
    environment_then: Environment | None,
) -> RunRecord:
    spec, inputs = session.spec, session.inputs
    seconds = writer.elapsed_s
    gpus = sum(device.kind != "cpu" for device in session.environment.devices)
    old = read_record(session.folder)
    changes = old.environment_changes if old else ()
    teachers = tuple(
        dict.fromkeys(stage.teacher.model for stage in spec.stages if stage.teacher is not None)
    )
    if environment_then:
        changes = (*changes, *compare_environments(environment_then, session.environment))
    return RunRecord(
        run_id=inputs.run_id,
        run_file_digest=inputs.run_file_digest,
        parent=inputs.parent,
        start_from=spec.start_from,
        seed=spec.seed,
        base_model=spec.base_model,
        base_weights_digest=session.inputs.base_weights_digest,
        datasets=tuple(stage.dataset for stage in spec.stages),
        weights_bits=spec.precision.weights_bits,
        compute=session.compute,
        environment=session.environment,
        environment_changes=changes,
        started_at=started_at,
        ended_at=datetime.now(UTC),
        working_seconds=round(seconds, 3),
        gpu_hours=round(seconds * gpus / 3600, 6),
        tokens=session.tokens,
        teacher_seconds=round(session.teacher_seconds, 3) if teachers else None,
        teachers=teachers,
        compute_estimate=compute_estimate(
            session.parameters,
            session.tokens,
            session.forward_tokens,
            session.teacher_parameters,
            session.teacher_tokens,
        ),
        state=state,
        code=code,
        message=message,
        steps=session.step,
        best_step=result.best_step if result else session.best_step,
        stages=tuple(outcome for _, outcome in sorted(session.outcomes.items())),
        adapter=result.adapter if result else None,
        sample=inputs.sample,
        custom=spec.script is not None,
    )


def _write_record(folder: RunFolder, record: RunRecord, result: Result | None) -> None:
    text = record.model_dump_json(by_alias=True, indent=2) + "\n"
    try:
        write_atomic(folder.record, text)
        if result is not None:
            # A copy beside the weights, so that the adapter says where it comes from
            # wherever it goes.
            write_atomic(folder.resolve(result.adapter.path) / "run_record.json", text)
    except OSError as error:
        sys.stderr.write(f"The record could not be written: {error}\n")

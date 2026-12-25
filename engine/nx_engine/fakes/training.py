"""A stand-in for the `training` module and for its worker, with made-up data.

Every number here comes from a formula, not from a training run. Each event says
`"sample": true`, and a screen must show that.

In a test or behind a screen:

    from nx_engine.fakes.training import FakeTraining, sample_spec

    training = FakeTraining()
    run = training.launch(sample_spec(), project_id="...", line_id="...")
    training.events(run.id)          # more of them each time, as with a real run

As a worker process, in the place of `python -m nx_trainer`:

    python -m nx_engine.fakes.training --run-dir <run folder> --scenario healthy --speed 60

It replays the scenario, or an event file that you give with `--events`, and obeys pause and
cancel like the real worker.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

from nx_engine.contracts.training import (
    AdapterFormat,
    AdapterResult,
    AdapterType,
    BaseModelRef,
    CheckpointEvent,
    CheckpointReason,
    ComputeEstimate,
    ComputeFormat,
    ControlCommand,
    DatasetRef,
    DeviceInfo,
    EndEvent,
    EndState,
    Environment,
    Event,
    EventReader,
    EventWriter,
    ExitCode,
    GpuUse,
    GraderRef,
    MemoryEvent,
    Method,
    Parent,
    PhaseEvent,
    PhaseName,
    Reinforcement,
    ResultFile,
    RowsEvent,
    Run,
    RunFolder,
    RunInputs,
    RunNotFoundError,
    RunRecord,
    RunSpec,
    RunState,
    RunStateError,
    Settings,
    Stage,
    StageEndEvent,
    StageOutcome,
    StartEvent,
    StepEvent,
    Target,
    TargetKind,
    Teacher,
    TrainingError,
    ValidationEvent,
    WarningEvent,
    file_digest,
    load_run_file,
    read_checkpoint,
    read_control,
    seal_checkpoint,
    write_atomic,
)

IS_FAKE = True

SAMPLE_PROJECT_ID = "01900000-0000-7000-8000-000000000001"
SAMPLE_LINE_ID = "01900000-0000-7000-8000-000000000011"

_START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
_GIB = 1024**3
_DEVICE = DeviceInfo(
    kind="nvidia", name="Sample GPU 24 GB", memory_bytes=24 * _GIB, driver="sample"
)

SAMPLE_ENVIRONMENT = Environment(
    code_version="sample",
    python="sample",
    system="sample",
    packages={"sample-package": "0"},
    devices=(_DEVICE,),
)


class Scenario(StrEnum):
    HEALTHY = "healthy"
    """Supervised tuning. Validation loss is lowest at two thirds, and the best checkpoint is
    not the last one."""
    WITH_PREFERENCES = "with_preferences"
    """Supervised tuning, then preference tuning with a rising margin."""
    STOPPED_EARLY = "stopped_early"
    NOT_A_NUMBER = "not_a_number"
    """The loss breaks at step 31."""
    OUT_OF_MEMORY = "out_of_memory"
    CRASHED = "crashed"
    """No `end` event."""


SAMPLE_GRADER = GraderRef(
    test_set_id="sample-graders", test_set_version=1, test_id="sample-grader-test"
)
"""Made up: no such test set or grader test exists."""


def sample_stage(method: Method, dataset: DatasetRef, settings: Settings | None = None) -> Stage:
    """A stage with what its method needs: `beta` for those that compare, and made-up graders
    for reinforcement tuning, or a made-up teacher."""
    settings = settings or Settings(beta=0.1 if method.compares else None)
    if method is Method.DISTIL_ON_POLICY:
        teacher = Teacher(model=BaseModelRef(id="sample/teacher", commit="0" * 40))
        return Stage(method=method, dataset=dataset, settings=settings, teacher=teacher)
    if method is not Method.GRPO:
        return Stage(method=method, dataset=dataset, settings=settings)
    return Stage(
        method=method,
        dataset=dataset,
        settings=settings,
        grader=SAMPLE_GRADER,
        reinforcement=Reinforcement(),
    )


def sample_spec(*, preferences: bool = False, name: str = "Sample run") -> RunSpec:
    """A run file with made-up IDs and digests. No such model or dataset exists."""
    stages = [
        Stage(
            method=Method.SFT,
            dataset=DatasetRef(version_id="sample-dataset-v1", digest="sha256:" + "0" * 64),
        )
    ]
    if preferences:
        stages.append(
            Stage(
                method=Method.DPO,
                dataset=DatasetRef(version_id="sample-preferences-v1", digest="sha256:" + "1" * 64),
                settings=Settings(epochs=1, learning_rate=1e-5, beta=0.1),
            )
        )
    return RunSpec(
        name=name,
        base_model=BaseModelRef(id="sample/model", commit="0" * 40),
        stages=tuple(stages),
        target=Target(kind=TargetKind.LOCAL_NVIDIA),
    )


def sample_events(
    scenario: Scenario = Scenario.HEALTHY,
    *,
    run_id: str = "sample-run",
    steps: int = 60,
    seconds_per_step: float = 5.0,
    seed: int = 0,
    worse_by: float = 0.0,
    compares: bool = False,
    has_teacher: bool = False,
) -> list[Event]:
    """All events of a made-up run. The same arguments always give the same events. `worse_by`
    is added to each validation loss of the first stage. `compares` says that the first stage
    learns from good and bad answers, and `has_teacher` that a teacher scores its answers."""
    noise = random.Random(seed)
    events: list[Event] = []
    elapsed = 0.0

    def add(event_class: type, **values: object) -> None:
        events.append(
            event_class(
                seq=len(events) + 1,
                at=_START + timedelta(seconds=elapsed),
                elapsed_s=round(elapsed, 3),
                sample=True,
                **values,
            )
        )

    def stage_end(stage: int, code: str, message: str, step: int, best: int) -> None:
        add(
            StageEndEvent,
            stage=stage,
            code=code,
            message=f"Sample: {message}",
            steps=step,
            best_step=best,
            result_step=best,
        )

    def end(state: EndState, code: str, message: str, **values: object) -> None:
        add(EndEvent, state=state, code=code, message=f"Sample: {message}", **values)

    add(
        StartEvent,
        run_id=run_id,
        worker="fake_worker 1",
        devices=(_DEVICE,),
        weights_bits=16,
        compute=ComputeFormat.BF16,
    )
    add(PhaseEvent, phase=PhaseName.CHECKING)
    elapsed += 2
    add(PhaseEvent, phase=PhaseName.LOADING_MODEL)
    elapsed += 20

    stages = 2 if scenario is Scenario.WITH_PREFERENCES else 1
    tokens = 0
    for stage in range(stages):
        preference = compares or stage == 1
        add(PhaseEvent, phase=PhaseName.READING_ROWS, stage=stage)
        elapsed += 3
        add(
            RowsEvent,
            stage=stage,
            train_rows=320,
            validation_rows=40,
            cut_rows=3,
            dropped_rows=0,
            longest_tokens=2310,
            total_tokens=150_000,
            answer_tokens=60_000,
            total_steps=steps,
        )
        if scenario is Scenario.OUT_OF_MEMORY:
            add(PhaseEvent, phase=PhaseName.TRAINING, stage=stage)
            end(
                EndState.FAILED,
                "out_of_memory",
                "The GPU ran out of memory in the first step.",
                next_step="Set the batch size from 2 to 1 and gradient accumulation from 8 to 16.",
                stage=stage,
                step=0,
            )
            return events
        add(PhaseEvent, phase=PhaseName.TRAINING, stage=stage)

        best_loss, best_step, without = math.inf, 0, 0
        check_every = max(1, steps // 10)
        for step in range(1, steps + 1):
            part = step / steps
            elapsed += seconds_per_step
            tokens += 2500
            broken = scenario is Scenario.NOT_A_NUMBER and step >= 31
            loss = 0.55 + 1.5 * math.exp(-4 * part) + noise.gauss(0, 0.03)
            margin = 1.2 * part + noise.gauss(0, 0.05) if preference else None
            if preference:
                loss = 0.7 - 0.35 * part + noise.gauss(0, 0.02)
            scored: dict[str, float] = {}
            if has_teacher:
                loss = 0.1 + 0.5 * math.exp(-3 * part) + noise.gauss(0, 0.01)
                scored = {
                    "same_token_share": round(0.85 - 0.3 * math.exp(-3 * part), 4),
                    "repeats": 0.0,
                }
            add(
                StepEvent,
                stage=stage,
                step=step,
                total_steps=steps,
                epoch=round(3 * part, 3),
                loss=None if broken else round(loss, 4),
                not_finite=("loss", "grad_norm") if broken else (),
                learning_rate=round((1e-5 if preference else 2e-4) * (1 - part), 10),
                grad_norm=None if broken else round(0.8 + 0.4 * noise.random(), 4),
                margin=None if margin is None else round(margin, 4),
                reward_chosen=None if margin is None else round(margin * 0.4, 4),
                reward_rejected=None if margin is None else round(-margin * 0.6, 4),
                **scored,
                **({"teacher_seconds": round(0.2 * step * seconds_per_step, 1)} if scored else {}),
                tokens=tokens,
                tokens_per_second=round(2500 / seconds_per_step * noise.uniform(0.95, 1.05), 1),
                gpus=(
                    GpuUse(
                        index=0,
                        use_percent=round(noise.uniform(88, 99), 1),
                        memory_used_bytes=17 * _GIB,
                    ),
                ),
                time_left_s=round(
                    (steps - step + (stages - 1 - stage) * steps) * seconds_per_step, 1
                )
                if step >= 3
                else None,
            )
            if step == 1:
                add(
                    MemoryEvent,
                    stage=stage,
                    step=step,
                    device=0,
                    weights_bytes=9 * _GIB,
                    adapter_bytes=_GIB // 4,
                    gradients_bytes=_GIB // 4,
                    optimizer_bytes=_GIB // 2,
                    activations_bytes=6 * _GIB,
                    cache_bytes=_GIB,
                    teacher_bytes=5 * _GIB if has_teacher else 0,
                    total_bytes=(22 if has_teacher else 17) * _GIB,
                    limit_bytes=24 * _GIB,
                )
            if broken:
                end(
                    EndState.FAILED,
                    "not_a_number",
                    f"The loss was not a number at step {step}. The checkpoint of step "
                    f"{best_step} is kept.",
                    next_step="Start again with half the learning rate.",
                    stage=stage,
                    step=step,
                    best_step=best_step,
                )
                return events
            if step % check_every == 0:
                # Lowest at two thirds, then it rises: the model learns the rows by heart.
                value = 0.72 + 1.8 * (part - 0.66) ** 2 + noise.gauss(0, 0.004) + worse_by
                if preference:
                    value = 0.68 - 0.25 * part + noise.gauss(0, 0.004)
                elapsed += 4
                better = value < best_loss
                if better:
                    best_loss, best_step, without = value, step, 0
                else:
                    without += 1
                add(
                    ValidationEvent,
                    stage=stage,
                    step=step,
                    loss=round(value, 4),
                    margin=None if margin is None else round(margin * 0.9, 4),
                    **scored,
                    best=better,
                    checks_without_improvement=without,
                )
                elapsed += 1
                add(
                    CheckpointEvent,
                    stage=stage,
                    step=step,
                    path=f"checkpoints/stage-{stage}/checkpoint-{step}",
                    bytes=300 * 1024**2,
                    reason=CheckpointReason.SCHEDULE,
                    best=better,
                )
                if scenario is Scenario.STOPPED_EARLY and without >= 2:
                    add(PhaseEvent, phase=PhaseName.SAVING, stage=stage)
                    reason = "Validation loss did not improve in 2 checks in a row."
                    stage_end(stage, "stopped_early", reason, step, best_step)
                    end(
                        EndState.SUCCEEDED,
                        "stopped_early",
                        reason,
                        stage=stage,
                        step=step,
                        best_step=best_step,
                        adapter="adapter/stage-0",
                    )
                    return events
            if scenario is Scenario.CRASHED and step == steps // 2:
                return events
        if stage == 0 and best_step < steps:
            add(
                WarningEvent,
                code="best_is_not_last",
                message=(
                    f"Sample: validation loss was lowest at step {best_step}. That checkpoint is "
                    "the result, not the last one."
                ),
                stage=stage,
                step=steps,
            )
        add(PhaseEvent, phase=PhaseName.SAVING, stage=stage)
        elapsed += 2
        stage_end(stage, "finished", "The part is finished.", steps, best_step)
    end(
        EndState.SUCCEEDED,
        "finished",
        "The run is finished.",
        stage=stages - 1,
        step=steps,
        best_step=best_step,
        adapter=f"adapter/stage-{stages - 1}",
    )
    return events


def sample_record(spec: RunSpec, run_id: str, events: Sequence[Event]) -> RunRecord | None:
    """The record that fits these events. None when they have no end."""
    last = events[-1] if events else None
    if not isinstance(last, EndEvent):
        return None
    steps = [event for event in events if isinstance(event, StepEvent)]
    tokens = steps[-1].tokens if steps else 0
    return RunRecord(
        run_id=run_id,
        run_file_digest=spec.digest,
        seed=spec.seed,
        base_model=spec.base_model,
        datasets=tuple(stage.dataset for stage in spec.stages),
        weights_bits=spec.precision.weights_bits,
        compute=ComputeFormat.BF16,
        environment=SAMPLE_ENVIRONMENT,
        started_at=events[0].at,
        ended_at=last.at,
        working_seconds=last.elapsed_s,
        gpu_hours=round(last.elapsed_s / 3600, 6),
        teacher_seconds=steps[-1].teacher_seconds if steps else None,
        tokens=tokens,
        compute_estimate=ComputeEstimate(flops=6 * 10**9 * tokens, method="Sample: made up"),
        state=last.state,
        code=last.code,
        message=last.message,
        steps=len(steps),
        best_step=last.best_step,
        stages=tuple(
            StageOutcome.model_validate(event.model_dump())
            for event in events
            if isinstance(event, StageEndEvent)
        ),
        sample=True,
    )


class FakeTraining:
    """Implements `Training` in memory. A run shows its events as time passes."""

    def __init__(
        self,
        *,
        scenario: Scenario = Scenario.HEALTHY,
        speed: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.scenario = scenario
        self.speed = speed
        """How many seconds of the made-up run pass in one real second."""
        self._clock = clock
        self._runs: dict[str, Run] = {}
        self._events: dict[str, list[Event]] = {}
        self._worked: dict[str, float] = {}
        self._since: dict[str, float | None] = {}
        self.problems: list[TrainingError] = []
        """What `check` finds. A test puts in what it needs."""

    def check(self, run_spec: RunSpec, *, project_id: str, line_id: str) -> list[TrainingError]:
        return list(self.problems)

    def launch(
        self,
        run_spec: RunSpec,
        *,
        project_id: str,
        line_id: str,
        override_reason: str | None = None,
    ) -> Run:
        run = Run(
            id=str(uuid4()),
            project_id=project_id,
            line_id=line_id,
            spec=run_spec,
            state=RunState.RUNNING,
            created_at=datetime.now(UTC),
            sample=True,
        )
        scenario = self.scenario
        if scenario is Scenario.HEALTHY and len(run_spec.stages) > 1:
            scenario = Scenario.WITH_PREFERENCES
        self._runs[run.id] = run
        self._events[run.id] = sample_events(
            scenario,
            run_id=run.id,
            seed=len(self._runs),
            has_teacher=run_spec.stages[0].teacher is not None,
        )
        self._worked[run.id] = 0.0
        self._since[run.id] = self._clock()
        return run

    def get_run(self, run_id: str) -> Run:
        run = self._runs.get(run_id)
        if run is None:
            raise RunNotFoundError(f"There is no run {run_id}.")
        seen = self._visible(run_id)
        if run.state is RunState.RUNNING and len(seen) == len(self._events[run_id]):
            last = seen[-1]
            if isinstance(last, EndEvent):
                changes = {
                    "state": RunState(last.state.value),
                    "reason": last.message if last.state is EndState.FAILED else None,
                    "next_step": last.next_step,
                    "ended_at": last.at,
                }
            else:
                changes = {
                    "state": RunState.FAILED,
                    "reason": "Sample: the worker stopped without a word.",
                    "next_step": "Resume the run from its last checkpoint.",
                    "ended_at": last.at,
                }
            run = self._change(run_id, **changes)
        return run

    def list_runs(self, line_id: str) -> Sequence[Run]:
        runs = [self.get_run(run.id) for run in self._runs.values() if run.line_id == line_id]
        return list(reversed(runs))

    def events(self, run_id: str, *, after_seq: int = 0) -> Sequence[Event]:
        self.get_run(run_id)
        return [event for event in self._visible(run_id) if event.seq > after_seq]

    def record(self, run_id: str) -> RunRecord | None:
        run = self.get_run(run_id)
        return sample_record(run.spec, run_id, self._visible(run_id))

    def result_files(self, run_id: str) -> Sequence[ResultFile]:
        if self.get_run(run_id).state is not RunState.SUCCEEDED:
            return ()
        return tuple(
            ResultFile(name=name, digest=hashlib.sha256(name.encode()).hexdigest(), size_bytes=1000)
            for name in ("adapter_model.safetensors", "adapter_config.json", "run.yaml")
        )

    def base_weights_digest(self, run_id: str) -> str | None:
        self.get_run(run_id)
        return "sha256:" + "2" * 64

    def pause(self, run_id: str) -> Run:
        self._need(run_id, "paused", RunState.RUNNING)
        self._worked[run_id] = self._elapsed(run_id)
        self._since[run_id] = None
        return self._change(run_id, state=RunState.PAUSED)

    def resume(self, run_id: str) -> Run:
        self._need(run_id, "resumed", RunState.PAUSED)
        self._since[run_id] = self._clock()
        return self._change(run_id, state=RunState.RUNNING)

    def cancel(self, run_id: str) -> Run:
        self._need(run_id, "cancelled", RunState.RUNNING, RunState.PAUSED, RunState.QUEUED)
        self._worked[run_id] = self._elapsed(run_id)
        self._since[run_id] = None
        return self._change(run_id, state=RunState.CANCELLED, ended_at=datetime.now(UTC))

    def _need(self, run_id: str, verb: str, *states: RunState) -> None:
        run = self.get_run(run_id)
        if run.state not in states:
            raise RunStateError(f"This run is {run.state.value}, so it cannot be {verb}.")

    def _change(self, run_id: str, **changes: object) -> Run:
        self._runs[run_id] = self._runs[run_id].model_copy(update=changes)
        return self._runs[run_id]

    def _elapsed(self, run_id: str) -> float:
        since = self._since[run_id]
        now = 0.0 if since is None else (self._clock() - since) * self.speed
        return self._worked[run_id] + now

    def _visible(self, run_id: str) -> list[Event]:
        elapsed = self._elapsed(run_id)
        return [event for event in self._events[run_id] if event.elapsed_s <= elapsed]


# --------------------------------------------------------------------------------------
# The fake worker process
# --------------------------------------------------------------------------------------

_KEPT_BY_WRITER = {"seq", "at", "elapsed_s", "sample", "type"}


def replay(
    folder: RunFolder,
    recorded: Sequence[Event],
    *,
    speed: float,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Write the recorded events into the run folder as if they happened now. Everything is
    marked as sample data, even when the recording comes from a real run."""
    before = EventReader(folder.events).read()
    writes = _CheckpointFiles(folder)
    most_seconds = writes.max_seconds
    passed = 0.0

    def clock() -> float:
        return passed

    todo = list(recorded)
    elapsed_before = 0.0
    begins_at = _last_checkpoint(before) if before else writes.fork_point()
    if before:
        elapsed_before = before[-1].elapsed_s
    if before or begins_at != (0, 0):
        todo = list(_after_checkpoint(*begins_at, todo, is_fork=not before))
    run_id = folder.path.name
    with EventWriter(
        folder.events, clock=clock, elapsed_before=elapsed_before, sample=True
    ) as writer:
        previous = todo[0].elapsed_s if todo else 0.0
        stage, step = 0, 0
        written: list[Event] = [*before]
        for event in todo:
            wait = max(0.0, event.elapsed_s - previous)
            previous = event.elapsed_s
            command = read_control(folder)
            if command is not None:
                pausing = command is ControlCommand.PAUSE
                if step:
                    writes.add(stage, step)
                    writer.write(
                        CheckpointEvent,
                        stage=stage,
                        step=step,
                        path=f"checkpoints/stage-{stage}/checkpoint-{step}",
                        bytes=300 * 1024**2,
                        reason=CheckpointReason.PAUSE if pausing else CheckpointReason.CANCEL,
                    )
                writer.write(
                    EndEvent,
                    state=EndState.PAUSED if pausing else EndState.CANCELLED,
                    code=command.value,
                    message=f"Sample: the run was {'paused' if pausing else 'cancelled'}.",
                    stage=stage,
                    step=step,
                )
                return ExitCode.PAUSED if pausing else ExitCode.CANCELLED
            if elapsed_before + passed + wait > most_seconds:
                return _out_of_time(folder, writer, writes, written, run_id)
            sleep(wait / speed)
            passed += wait
            values = {
                name: getattr(event, name)
                for name in type(event).model_fields
                if name not in _KEPT_BY_WRITER
            }
            if isinstance(event, StartEvent):
                values["run_id"] = run_id
                values["resumed_from_step"] = begins_at[1] or None
            if isinstance(event, CheckpointEvent):
                writes.add(event.stage, event.step)
            if isinstance(event, StepEvent):
                stage, step = event.stage, event.step
            if isinstance(event, StageEndEvent):
                writes.add_adapter(event.stage, event.result_step)
            new = writer.write(type(event), **values)
            written.append(new)  # type: ignore[arg-type]
    _write_record(folder, writes, run_id, written)
    if not todo or not isinstance(todo[-1], EndEvent):
        return 1  # a crash
    return ExitCode.SUCCEEDED if todo[-1].state is EndState.SUCCEEDED else ExitCode.FAILED


def _write_record(
    folder: RunFolder, writes: _CheckpointFiles, run_id: str, written: Sequence[Event]
) -> None:
    if not folder.run_file.exists():
        return
    record = sample_record(load_run_file(folder.run_file), run_id, written)
    if record is not None:
        record = record.model_copy(update={"parent": writes.parent})
        write_atomic(folder.record, record.model_dump_json(by_alias=True, indent=2) + "\n")


def _out_of_time(
    folder: RunFolder,
    writer: EventWriter,
    writes: _CheckpointFiles,
    written: list[Event],
    run_id: str,
) -> int:
    """What the real worker does when `RunInputs.max_seconds` is nearly up."""
    checks = [event for event in written if isinstance(event, ValidationEvent) and event.best]
    steps = [event for event in written if isinstance(event, StepEvent)]
    if not checks:
        message = "Sample: the time was up before the first check."
        writer.write(EndEvent, state=EndState.FAILED, code="time_limit", message=message)
        return ExitCode.FAILED
    best, last = checks[-1], steps[-1]
    message = f"Sample: the time was up, so the run stopped at step {last.step}."
    values: dict[str, Any] = {"stage": last.stage, "code": "time_limit", "message": message}
    writes.add_adapter(last.stage, best.step)
    end = writer.write(
        StageEndEvent, steps=last.step, best_step=best.step, result_step=best.step, **values
    )
    written.append(end)  # type: ignore[arg-type]
    values |= {"step": last.step, "best_step": best.step}
    end = writer.write(EndEvent, state=EndState.SUCCEEDED, **values)
    written.append(end)  # type: ignore[arg-type]
    _write_record(folder, writes, run_id, written)
    return ExitCode.SUCCEEDED


def _last_checkpoint(events: Sequence[Event]) -> tuple[int, int]:
    for event in reversed(events):
        if isinstance(event, CheckpointEvent):
            return event.stage, event.step
    return 0, 0


class _CheckpointFiles:
    """Folders that look like checkpoints and adapters, so that a run can be forked and another
    one can start from it. They hold no weights."""

    def __init__(self, folder: RunFolder) -> None:
        self._folder = folder
        self._spec: RunSpec | None = None
        self._inputs: RunInputs | None = None
        if folder.run_file.exists() and folder.inputs.exists():
            self._spec = load_run_file(folder.run_file)
            self._inputs = RunInputs.model_validate_json(folder.inputs.read_bytes())

    def fork_point(self) -> tuple[int, int]:
        if self._inputs is None or self._inputs.start_checkpoint is None:
            return 0, 0
        state = read_checkpoint(self._folder.resolve(self._inputs.start_checkpoint))
        return (state.stage, state.step) if state else (0, 0)

    @property
    def max_seconds(self) -> float:
        most = self._inputs.max_seconds if self._inputs else None
        return math.inf if most is None else most

    @property
    def parent(self) -> Parent | None:
        return self._inputs.parent if self._inputs else None

    def add(self, stage: int, step: int) -> None:
        if self._spec is None or self._inputs is None:
            return
        folder = self._folder.checkpoints / f"stage-{stage}" / f"checkpoint-{step}"
        write_atomic(folder / "sample.txt", "This is sample data. It holds no weights.\n")
        seal_checkpoint(
            folder,
            run_id=self._inputs.run_id,
            run_file_digest=self._inputs.run_file_digest,
            base_model=self._spec.base_model,
            weights_bits=self._spec.precision.weights_bits,
            adapter=self._spec.adapter.model_dump(mode="json"),
            stage=stage,
            step=step,
            tokens=0,
            forward_tokens=0,
            tracker={},
            environment=SAMPLE_ENVIRONMENT,
        )

    def add_adapter(self, stage: int, step: int) -> None:
        if self._spec is None or self._inputs is None:
            return
        spec, run_id = self._spec, self._inputs.run_id
        is_mlx = spec.target.kind is TargetKind.LOCAL_APPLE
        is_whole = spec.adapter.type is AdapterType.NONE
        folder = self._folder.adapter / f"stage-{stage}"
        if is_whole:
            kind, name = AdapterFormat.MODEL, "model.safetensors"
            kind = AdapterFormat.MLX_MODEL if is_mlx else kind
        else:
            kind, name = AdapterFormat.PEFT, "adapter_model.safetensors"
            if is_mlx:
                kind, name = AdapterFormat.MLX, "adapters.safetensors"
        weights = folder / name
        note = {"sample": "Made up. It holds no weights.", "run": run_id, "stage": str(stage)}
        head = json.dumps({"__metadata__": note}).encode()
        folder.mkdir(parents=True, exist_ok=True)
        weights.write_bytes(len(head).to_bytes(8, "little") + head)
        config = {
            "peft_type": "LORA",
            "r": spec.adapter.rank,
            "lora_alpha": spec.adapter.alpha,
            "base_model_name_or_path": spec.base_model.id,
            "revision": spec.base_model.commit,
        }
        if is_whole:
            write_atomic(folder / "config.json", json.dumps(note, indent=2) + "\n")
        else:
            write_atomic(folder / "adapter_config.json", json.dumps(config, indent=2) + "\n")
        result = AdapterResult(
            path=f"adapter/stage-{stage}",
            digest=file_digest(weights),
            format=kind,
            base_model=spec.base_model,
            weights_bits=spec.precision.weights_bits,
            stage=stage,
            step=step,
        )
        write_atomic(folder / "nx_adapter.json", result.model_dump_json(indent=2) + "\n")


def _after_checkpoint(
    stage: int, step: int, recorded: Sequence[Event], *, is_fork: bool
) -> Iterator[Event]:
    """What a resumed worker would write: a new start, then the steps after the checkpoint. A
    fork begins with the check of its checkpoint, when that was the best one."""
    for event in recorded:
        if isinstance(event, StartEvent | EndEvent):
            yield event
        elif isinstance(event, PhaseEvent):
            if event.stage is None or event.stage >= stage:
                yield event
        elif isinstance(event, RowsEvent | StageEndEvent):
            if event.stage >= stage:
                yield event
        else:
            at = (event.stage or 0, event.step or 0)
            begins = isinstance(event, ValidationEvent) and event.best and is_fork
            if at > (stage, step) or (at == (stage, step) and begins):
                yield event


def _made_up_result(folder: RunFolder) -> dict[str, Any]:
    """Some settings are better than others, so that a search has something to find. The best
    learning rate is 8e-5, and the best rank is 16. This is made up, and true for no model."""
    if not folder.run_file.exists():
        return {}
    spec = load_run_file(folder.run_file)
    settings = spec.stages[0].settings
    away = math.log10(settings.learning_rate / 8e-5)
    usual = math.log10(2e-4 / 8e-5)
    worse = 0.12 * (away**2 - usual**2) + 0.01 * abs(math.log2(spec.adapter.rank / 16))
    if spec.seed != RunSpec.model_fields["seed"].default:
        worse += random.Random(spec.seed).gauss(0, 0.004)
    return {
        "steps": max(10, round(20 * settings.epochs)),
        "worse_by": worse,
        "compares": spec.stages[0].method.compares,
        "has_teacher": spec.stages[0].teacher is not None,
    }


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m nx_engine.fakes.training",
        description="A fake training worker. It writes made-up events and trains nothing.",
    )
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, help="Accepted like the real worker, not used.")
    parser.add_argument("--teacher-dir", type=Path, action="append", help="Not used either.")
    parser.add_argument("--scenario", type=Scenario, default=Scenario.HEALTHY, choices=Scenario)
    parser.add_argument("--events", type=Path, help="Replay this event file, not a scenario.")
    parser.add_argument(
        "--speed", type=float, default=60.0, help="Seconds of the run in one real second."
    )
    options = parser.parse_args(arguments)
    if options.speed <= 0:
        parser.error("--speed must be more than 0")
    folder = RunFolder(options.run_dir)
    if options.events:
        recorded = EventReader(options.events).read()
        if not recorded:
            parser.error(f"There are no events in {options.events}")
    else:
        recorded = sample_events(
            options.scenario, run_id=folder.path.name, **_made_up_result(folder)
        )
    return replay(folder, recorded, speed=options.speed)


if __name__ == "__main__":
    sys.exit(main())

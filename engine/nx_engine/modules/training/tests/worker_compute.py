"""Stands in for `compute` and starts a real worker process for each run."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import nx_engine
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    ComputeRun,
    DoesNotFitError,
    Estimate,
    FitResult,
    Gpu,
    GpuVendor,
    Machine,
    OperatingSystem,
    Override,
    RunSpec,
    RunState,
    Workload,
)
from nx_engine.contracts.training import (
    ControlCommand,
    EventReader,
    ExitCode,
    RunFolder,
    clear_control,
    write_control,
)
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OTHER_STUDENT_ID, FakeCatalogue, make_model
from nx_engine.fakes.compute import FakeCompute, workstation

TINY_ID = "sample/tiny-student"
TINIEST_ID = "sample/tiniest-student"
MODELS = [OPEN_STUDENT_ID, OTHER_STUDENT_ID, TINY_ID]


def mac(**gpu: Any) -> Machine:
    """A made-up Mac with Apple Silicon."""
    card = Gpu(
        id="apple-0",
        vendor=GpuVendor.APPLE,
        name="Sample chip GPU",
        memory_total_bytes=16_000_000_000,
        memory_free_bytes=12_000_000_000,
        shares_system_memory=True,
        can_train=True,
        can_serve=True,
    )
    return replace(
        workstation(),
        os=OperatingSystem.MACOS,
        architecture="arm64",
        gpus=(replace(card, **gpu),),
    )


class WorkerCompute(FakeCompute):
    """Starts a worker process for each run, one after the other, and reads its exit code.

    The runner of `compute` does the same. This one is only as good as the tests need.
    """

    def __init__(self, **options: Any) -> None:
        super().__init__(finish_runs=False, **options)
        self.command: list[str] = [sys.executable, "-m", "nx_engine.fakes.training"]
        self.python_path = [Path(nx_engine.__file__).parent.parent]
        self.scenarios: dict[str, str] = {}
        """Model ID to the scenario of the fake worker."""
        self.too_large: set[str] = set()
        self.planned: tuple[int, int | None] | None = None
        """Seconds and micros of the estimate, when a test needs others."""
        self.speed = 100_000.0
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.arguments: dict[str, list[str]] = {}
        self.queue: list[str] = []

    def estimate(self, run_spec: RunSpec | Workload, target_id: str = LOCAL_TARGET_ID) -> Estimate:
        found = super().estimate(run_spec, target_id)
        if self.planned:
            seconds, micros = self.planned
            found = replace(
                found,
                time=replace(found.time, high_seconds=seconds),
                cost=replace(found.cost, high_micros=micros),
            )
        if not isinstance(run_spec, Workload) and self._model(run_spec) in self.too_large:
            return replace(
                found, fit=FitResult.DOES_NOT_FIT, headline="Needs 40 GB, and 22 GB are free."
            )
        return found

    @staticmethod
    def _model(run_spec: RunSpec) -> str:
        model: Any = run_spec["base_model"]
        return str(model["id"])

    def submit(
        self,
        run_spec: RunSpec,
        target_id: str = LOCAL_TARGET_ID,
        *,
        run_id: str,
        run_dir: Path,
        model_dir: Path,
        teacher_dirs: Sequence[Path] = (),
        override: Override | None = None,
    ) -> ComputeRun:
        estimate = self.estimate(run_spec, target_id)
        if estimate.is_blocked and override is None:
            raise DoesNotFitError(estimate.headline, estimate=estimate)
        super().submit(
            run_spec,
            target_id,
            run_id=run_id,
            run_dir=run_dir,
            model_dir=model_dir,
            teacher_dirs=teacher_dirs,
            override=override or Override(reason="checked above", actor="test"),
        )
        if override is None:
            del self.overrides[run_id]
        arguments = ["--run-dir", str(run_dir), "--model-dir", str(model_dir)]
        arguments += [word for folder in teacher_dirs for word in ("--teacher-dir", str(folder))]
        if "nx_engine.fakes.training" in self.command:
            scenario = self.scenarios.get(self._model(run_spec), "healthy")
            arguments += ["--scenario", scenario, "--speed", str(self.speed)]
        self.arguments[run_id] = arguments
        self.runs[run_id] = replace(self.runs[run_id], state=RunState.QUEUED, started_at=None)
        self.queue.append(run_id)
        self._next()
        return self.runs[run_id]

    def _next(self) -> None:
        if self.queue and all(p.poll() is not None for p in self.processes.values()):
            run_id = self.queue.pop(0)
            folder = self.runs[run_id].run_dir
            assert folder is not None
            clear_control(RunFolder(folder))
            self.processes[run_id] = subprocess.Popen(
                [*self.command, *self.arguments[run_id]],
                env=os.environ | {"PYTHONPATH": os.pathsep.join(map(str, self.python_path))},
                stderr=subprocess.PIPE,
            )
            self.runs[run_id] = replace(
                self.runs[run_id], state=RunState.RUNNING, started_at=datetime.now(UTC)
            )

    def get_run(self, run_id: str) -> ComputeRun:
        for other, process in self.processes.items():
            run = self.runs[other]
            if run.state is RunState.RUNNING and process.poll() is not None:
                states: dict[int, RunState] = {
                    ExitCode.SUCCEEDED: RunState.SUCCEEDED,
                    ExitCode.PAUSED: RunState.PAUSED,
                    ExitCode.CANCELLED: RunState.CANCELLED,
                }
                state = states.get(process.returncode)
                self.runs[other] = replace(
                    run,
                    state=state or RunState.FAILED,
                    ended_at=None if state is RunState.PAUSED else datetime.now(UTC),
                    gpu_seconds=self._working_time(run),
                )
        self._next()
        return super().get_run(run_id)

    @staticmethod
    def _working_time(run: ComputeRun) -> int:
        """Of the whole run, with the time before a pause."""
        assert run.run_dir is not None
        events = EventReader(RunFolder(run.run_dir).events).read()
        return round(events[-1].elapsed_s) if events else 0

    def pause(self, run_id: str) -> ComputeRun:
        folder = self.runs[run_id].run_dir
        assert folder is not None
        write_control(RunFolder(folder), ControlCommand.PAUSE)
        return self.runs[run_id]

    def resume(self, run_id: str) -> ComputeRun:
        self.runs[run_id] = replace(
            self.runs[run_id], state=RunState.QUEUED, ended_at=None, reason=None, next_step=None
        )
        self.queue.append(run_id)
        return self.get_run(run_id)

    def cancel(self, run_id: str) -> ComputeRun:
        run = self.runs[run_id]
        if run.state is RunState.RUNNING:
            assert run.run_dir is not None
            write_control(RunFolder(run.run_dir), ControlCommand.CANCEL)
        elif not run.state.is_final:
            self.queue = [other for other in self.queue if other != run_id]
            self.runs[run_id] = replace(run, state=RunState.CANCELLED, ended_at=datetime.now(UTC))
        return self.runs[run_id]

    def stop(self) -> None:
        self.queue.clear()
        for process in self.processes.values():
            process.kill()
            process.wait()


def catalogue_with_files(folder: Path) -> FakeCatalogue:
    """The made-up models, with two tiny ones, as if all of them had been downloaded."""
    models = [
        *FakeCatalogue().models.values(),
        make_model(TINY_ID, name="Sample Tiny Student", parameters=1_000_000),
        make_model(TINIEST_ID, name="Sample Tiniest Student", parameters=100_000),
    ]
    catalogue = FakeCatalogue(models)
    for model in models:
        place = folder / model.id.replace("/", "--")
        place.mkdir(parents=True, exist_ok=True)
        (place / "model.safetensors").write_bytes(b"sample")
        catalogue.put_local_files(model.id, place)
    return catalogue

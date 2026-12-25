"""A stand-in for the `compute` module, with made-up data.

The computer, the GPU and every number here are invented. Use it to build and test
your module before the real one is there:

    from nx_engine.fakes.compute import FakeCompute

    compute = FakeCompute()                       # a computer with a 24 GB NVIDIA GPU
    compute = FakeCompute(machine=laptop())       # a laptop without a GPU
    compute = FakeCompute(finish_runs=False)      # runs stay `running` until `finish`
"""

from __future__ import annotations

import contextlib
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import psutil

from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Ability,
    ClusterAddress,
    ClusterApi,
    ComputeRun,
    CostEstimate,
    DoesNotFitError,
    Estimate,
    EstimatePart,
    FitResult,
    Gpu,
    GpuVendor,
    InstalledPack,
    Machine,
    Method,
    OperatingSystem,
    Override,
    PackError,
    PackKind,
    PackMissingError,
    PackState,
    PackStatus,
    ProbeReport,
    RunEvent,
    RunNotFoundError,
    RunSpec,
    RunSpecError,
    RunState,
    RunStateError,
    Suggestion,
    Target,
    TargetKind,
    TargetNotFoundError,
    TargetUnreachableError,
    TimeEstimate,
    Verdict,
    Workload,
)

IS_FAKE = True

SERVER_TARGET_ID = "01900000-0000-7000-8000-0000000000c1"
_GB = 1_000_000_000
_NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
_VERSION = "0.0.0-sample"
_MODEL = ("llama-server", "llama-quantize", "convert", "convert-adapter")


def workstation() -> Machine:
    """A made-up computer with one NVIDIA GPU."""
    return Machine(
        os=OperatingSystem.LINUX,
        os_version="Sample Linux 1.0",
        architecture="x86_64",
        processor="Sample Processor",
        cores=16,
        memory_total_bytes=64 * _GB,
        memory_free_bytes=48 * _GB,
        disk_total_bytes=1000 * _GB,
        disk_free_bytes=600 * _GB,
        is_virtual=False,
        is_remote_session=False,
        gpus=(
            Gpu(
                id="GPU-sample-0",
                vendor=GpuVendor.NVIDIA,
                name="Sample GPU 24 GB",
                memory_total_bytes=24 * _GB,
                memory_free_bytes=22 * _GB,
                driver_version="999.99",
                can_train=True,
                can_serve=True,
            ),
        ),
    )


def laptop() -> Machine:
    """A made-up company laptop without a GPU."""
    return replace(
        workstation(),
        os=OperatingSystem.WINDOWS,
        os_version="Sample Windows 11",
        memory_total_bytes=16 * _GB,
        memory_free_bytes=8 * _GB,
        disk_free_bytes=120 * _GB,
        gpus=(),
    )


def _trains_all_weights(run_spec: RunSpec) -> bool:
    adapter = run_spec.get("adapter")
    return isinstance(adapter, Mapping) and adapter.get("type") == "none"


def sample_events() -> list[dict[str, object]]:
    """What a made-up training run writes. The real format belongs to `training`."""
    events: list[dict[str, object]] = [{"type": "start", "sample": True}]
    events += [
        {"type": "step", "step": step, "loss": round(2.0 / step, 4), "sample": True}
        for step in range(1, 6)
    ]
    events.append({"type": "end", "state": "succeeded", "sample": True})
    return events


class FakeCompute:
    """Keeps everything in memory. It opens no connection, and starts a process only for the
    `commands` that a test gives."""

    is_fake = True

    def __init__(
        self,
        *,
        machine: Machine | None = None,
        finish_runs: bool = True,
        fit: FitResult | None = None,
        packs: Mapping[PackKind, Path] | None = None,
        commands: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        """`fit` forces the result of every estimate. `packs` maps the kinds that
        are installed to their folders; by default all are, in a folder that does
        not exist. `commands` says what to start in place of a program of a pack, for
        example {"llama-server": [sys.executable, "stand_in.py"]}."""
        self.commands = dict(commands or {})
        self.clusters: dict[str, ClusterApi] = {}
        self.programs: dict[str, FakeProgram] = {}
        self.machine = workstation() if machine is None else machine
        self.busy: float | None = None
        """What `gpu_use` says of every GPU, in percent."""
        self.finish_runs = finish_runs
        self.forced_fit = fit
        self.runs: dict[str, ComputeRun] = {}
        self.run_specs: dict[str, RunSpec] = {}
        self.teacher_dirs: dict[str, tuple[Path, ...]] = {}
        self.overrides: dict[str, Override] = {}
        self.run_events: dict[str, list[RunEvent]] = {}
        self.installed: dict[PackKind, Path] = (
            {kind: Path("/sample/packs") / kind.value for kind in PackKind}
            if packs is None
            else dict(packs)
        )

    # probe and estimate

    def probe(self, *, refresh: bool = False) -> ProbeReport:
        gpu = max(
            (g for g in self.machine.gpus if g.can_train),
            key=lambda g: g.memory_total_bytes or 0,
            default=None,
        )
        available = (gpu.memory_free_bytes or 0) if gpu else 0
        sizes = (("1B", 1), ("8B", 8), ("70B", 70))
        verdicts = []
        for method, bytes_per_weight in (
            (Method.CHAT, 0.6),
            (Method.QLORA_4BIT, 0.8),
            (Method.LORA, 2.4),
            (Method.DPO, 2.6),
        ):
            for size, billions in sizes:
                needed = int(billions * bytes_per_weight * _GB)
                fits = needed <= available
                verdicts.append(
                    Verdict(
                        method=method,
                        model_size=size,
                        parameters=billions * _GB,
                        ability=Ability.RUNS if fits else Ability.DOES_NOT_RUN,
                        reason="Sample data. This is not a real check.",
                        missing=None if fits else "Sample: not enough GPU memory",
                        alternatives=() if fits else ("Use a GPU server.", "Use a smaller model."),
                        needed_bytes=needed,
                        available_bytes=available,
                    )
                )
        return ProbeReport(
            machine=self.machine,
            chosen_gpu_id=gpu.id if gpu else None,
            chosen_by_user=False,
            verdicts=tuple(verdicts),
            notes=("Sample data. This is not your computer.",),
            checked_at=_NOW,
            duration_ms=5,
        )

    def estimate(self, run_spec: RunSpec | Workload, target_id: str = LOCAL_TARGET_ID) -> Estimate:
        self._target(target_id)
        if not isinstance(run_spec, Workload) and not run_spec:
            raise RunSpecError("The run file is empty.")
        gpu = self.probe().chosen_gpu
        limit = gpu.memory_free_bytes if gpu else None
        weights = (
            run_spec.model.parameters * run_spec.weight_bits // 8
            if isinstance(run_spec, Workload)
            else 8 * _GB
        )
        parts = [
            EstimatePart(
                name="weights",
                label="Model weights",
                bytes=weights,
                formula="sample: parameters × bits ÷ 8",
            )
        ]
        if not isinstance(run_spec, Workload) and _trains_all_weights(run_spec):
            # From 16 bits: 32 for each weight and its gradient, and two such values of AdamW.
            parts = [
                EstimatePart(
                    name=name, label=label, bytes=times * weights, formula=f"sample: {bits} bits"
                )
                for name, label, times, bits in (
                    ("weights", "Model weights", 2, 32),
                    ("gradients", "Gradients", 2, 32),
                    ("optimiser", "Optimiser", 4, 64),
                )
            ]
        rest = max(weights // 10, _GB)
        total = sum(part.bytes for part in parts) + rest
        if self.forced_fit is not None:
            fit = self.forced_fit
        elif limit is None:
            fit = FitResult.UNKNOWN
        elif total > limit:
            fit = FitResult.DOES_NOT_FIT
        elif total > limit * 0.9:
            fit = FitResult.MAY_NOT_FIT
        else:
            fit = FitResult.FITS
        return Estimate(
            target_id=target_id,
            fit=fit,
            headline="Sample estimate. These numbers are made up.",
            memory=(
                *parts,
                EstimatePart(
                    name="overhead", label="Everything else", bytes=rest, formula="sample: 10%"
                ),
            ),
            memory_bytes=total,
            memory_limit_bytes=limit,
            disk=(
                EstimatePart(
                    name="checkpoints", label="Checkpoints", bytes=2 * _GB, formula="sample"
                ),
            ),
            disk_bytes=2 * _GB,
            disk_free_bytes=self.machine.disk_free_bytes,
            time=TimeEstimate(low_seconds=1800, high_seconds=3600, basis="Sample data"),
            cost=CostEstimate(
                low_micros=1_000_000, high_micros=2_000_000, currency="USD", basis="Sample data"
            ),
            warnings=("Sample data",),
            suggestion=Suggestion(
                text="Sample: load the weights in 4 bits.",
                changes={"precision.weights_bits": 4},
                memory_bytes=weights // 4 + rest,
            )
            if fit is FitResult.DOES_NOT_FIT
            else None,
        )

    # runs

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
        if run_id in self.runs:
            return self.runs[run_id]
        estimate = self.estimate(run_spec, target_id)
        if estimate.is_blocked and override is None:
            raise DoesNotFitError("Sample: this run does not fit.", estimate=estimate)
        if override is not None:
            self.overrides[run_id] = override
        self.run_specs[run_id] = run_spec
        self.teacher_dirs[run_id] = tuple(teacher_dirs)
        self.run_events[run_id] = []
        self.runs[run_id] = ComputeRun(
            id=run_id,
            target_id=target_id,
            state=RunState.RUNNING,
            created_at=_NOW,
            started_at=_NOW,
            run_dir=run_dir,
        )
        if self.finish_runs:
            self.emit(run_id, *sample_events())
            self.finish(run_id)
        return self.runs[run_id]

    def emit(self, run_id: str, *events: Mapping[str, object]) -> None:
        """For tests: the worker writes these events."""
        log = self.run_events[self.get_run(run_id).id]
        log += [
            RunEvent(run_id=run_id, number=len(log) + n, data=data)
            for n, data in enumerate(events, start=1)
        ]

    def finish(
        self,
        run_id: str,
        state: RunState = RunState.SUCCEEDED,
        *,
        reason: str | None = None,
    ) -> ComputeRun:
        """For tests: the worker ends."""
        self.runs[run_id] = replace(
            self.get_run(run_id),
            state=state,
            ended_at=_NOW,
            reason=reason,
            gpu_seconds=60,
        )
        return self.runs[run_id]

    def get_run(self, run_id: str) -> ComputeRun:
        try:
            return self.runs[run_id]
        except KeyError:
            raise RunNotFoundError(f"There is no run with the ID {run_id}.") from None

    def events(self, run_id: str, *, after: int = 0, limit: int = 1000) -> list[RunEvent]:
        self.get_run(run_id)
        return [e for e in self.run_events[run_id] if e.number > after][:limit]

    def pause(self, run_id: str) -> ComputeRun:
        return self._move(run_id, RunState.RUNNING, RunState.PAUSED)

    def resume(self, run_id: str) -> ComputeRun:
        return self._move(run_id, RunState.PAUSED, RunState.RUNNING)

    def cancel(self, run_id: str) -> ComputeRun:
        run = self.get_run(run_id)
        return run if run.state.is_final else self.finish(run_id, RunState.CANCELLED)

    def _move(self, run_id: str, expected: RunState, new: RunState) -> ComputeRun:
        run = self.get_run(run_id)
        if run.state is not expected:
            raise RunStateError(f"The run is {run.state.value}, so this is not possible.")
        self.runs[run_id] = replace(run, state=new)
        return self.runs[run_id]

    # targets and packs

    def gpu_use(self, gpu_id: str) -> float | None:
        return self.busy

    def run_at_work(self, target_id: str = LOCAL_TARGET_ID) -> ComputeRun | None:
        for run in self.runs.values():
            if run.target_id == target_id and run.state is RunState.RUNNING:
                return run
        return None

    def targets(self) -> list[Target]:
        return [
            Target(
                id=LOCAL_TARGET_ID,
                kind=TargetKind.LOCAL,
                name="Sample: this computer",
                gpus=self.machine.gpus,
                is_reachable=True,
                checked_at=_NOW,
            ),
            Target(
                id=SERVER_TARGET_ID,
                kind=TargetKind.SSH,
                name="Sample: GPU server",
                gpus=workstation().gpus,
                is_reachable=True,
                checked_at=_NOW,
            ),
        ]

    def _target(self, target_id: str) -> Target:
        for target in self.targets():
            if target.id == target_id:
                return target
        raise TargetNotFoundError(f"There is no computer or server with the ID {target_id}.")

    def packs(self) -> list[PackStatus]:
        return [self._status(kind) for kind in PackKind]

    def _status(self, kind: PackKind) -> PackStatus:
        ready = kind in self.installed
        return PackStatus(
            kind=kind,
            name=f"Sample: {kind.value}",
            state=PackState.READY if ready else PackState.NOT_INSTALLED,
            installed_versions=(_VERSION,) if ready else (),
            newest_version=_VERSION,
            download_bytes=_GB,
            installed_bytes=2 * _GB if ready else None,
        )

    def install_pack(self, kind: PackKind, *, from_file: Path | None = None) -> PackStatus:
        self.installed.setdefault(kind, Path("/sample/packs") / kind.value)
        return self._status(kind)

    def require_pack(self, kind: PackKind, version: str | None = None) -> InstalledPack:
        if kind not in self.installed or version not in (None, _VERSION):
            raise PackMissingError(f"The add-on pack “{kind.value}” is not installed.")
        root = self.installed[kind]
        return InstalledPack(
            kind=kind,
            version=_VERSION,
            root=root,
            programs={"python": root / "bin" / "python"} | {name: root / name for name in _MODEL},
        )

    def start_program(
        self,
        kind: PackKind,
        program: str,
        arguments: Sequence[str],
        *,
        folder: Path,
        log: Path,
        used_by: str,
        environment: Mapping[str, str] | None = None,
    ) -> FakeProgram:
        self.require_pack(kind)
        if program not in self.commands:
            raise PackError(f"Sample: there is no command for “{program}”.")
        with log.open("ab") as output:
            process = subprocess.Popen(
                [*self.commands[program], *arguments],
                cwd=folder,
                env={**os.environ, **(environment or {})},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        started = FakeProgram(process, used_by)
        self.programs[started.key] = started
        return started

    def open_cluster(self, address: ClusterAddress, *, for_questions: bool = False) -> ClusterApi:
        """One that a test has put into `clusters`."""
        if address.api not in self.clusters:
            raise TargetUnreachableError("The cluster does not answer.")
        return self.clusters[address.api]

    def find_program(self, key: str) -> FakeProgram | None:
        found = self.programs.get(key)
        return found if found and found.is_running() else None


class FakeProgram:
    """A real process that a test asked for. It does not outlive the test."""

    def __init__(self, process: subprocess.Popen[bytes], used_by: str) -> None:
        self.process = process
        self.used_by = used_by

    @property
    def key(self) -> str:
        return f"sample:{self.process.pid}"

    def is_running(self) -> bool:
        return self.process.poll() is None

    @property
    def exit_code(self) -> int | None:
        return self.process.poll()

    def end(self) -> bool:
        """With everything that it has started, like the real one."""
        with contextlib.suppress(psutil.Error):
            for child in psutil.Process(self.process.pid).children(recursive=True):
                with contextlib.suppress(psutil.Error):
                    child.kill()
        self.process.kill()
        self.process.wait(timeout=10)
        return True

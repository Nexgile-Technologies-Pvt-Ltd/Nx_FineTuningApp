"""Where a run trains. This computer is one place, a GPU server is another."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from nx_engine.contracts.compute import (
    ComputeError,
    Gpu,
    GpuVendor,
    InstalledPack,
    PackKind,
    RunPriority,
    RunState,
)
from nx_engine.modules.compute.runs.code import worker_code
from nx_engine.modules.compute.runs.processes import Worker, clean_environment, system_path

LOG = "worker.log"
CODE = "worker.pyz"
CACHE = "cache"


@dataclass(frozen=True, slots=True, kw_only=True)
class Job:
    """What a place needs to know about a run."""

    run_id: str
    run_dir: Path
    model_dir: Path
    teacher_dirs: Sequence[Path] = ()
    pack_kind: PackKind
    pack_version: str
    process: str | None = None
    is_there: bool = False
    """Only for a server: files of this run can be on it."""
    even_if_busy: bool = False
    """The user knows that somebody else uses the GPU, and wants the run to start."""
    unit: str = ""
    """The business unit. Only the cluster asks for it, and for the two below."""
    priority: RunPriority = RunPriority.NORMAL
    interruptions: int = 0


@dataclass(frozen=True, slots=True)
class Ending:
    """How a run ended, or why it stands still."""

    state: RunState
    """QUEUED means that it starts again by itself."""
    reason: str | None = None
    next_step: str | None = None
    is_busy: bool = False


@dataclass(frozen=True, slots=True)
class Waiting:
    """Why a run does not train now, although its place takes care of it."""

    reason: str
    next_step: str | None = None
    expected_start: datetime | None = None
    interruptions: int = 0


class Running(Protocol):
    """A worker that was started."""

    @property
    def key(self) -> str:
        """Another one after each new start of the worker."""
        ...

    @property
    def is_connected(self) -> bool:
        """False while the line to a server is down. The run goes on there."""
        ...

    @property
    def where(self) -> str | None:
        """The name of the server. None for this computer."""
        ...

    @property
    def step(self) -> str | None:
        """What the app does for the run now, while the worker does nothing."""
        ...

    @property
    def waiting(self) -> Waiting | None:
        """Only on the cluster: the run is in the queue, before its first start or again."""
        ...

    @property
    def ending(self) -> Ending | None:
        """What the place knows about the end when the worker has not said it."""
        ...

    def is_running(self) -> bool:
        """Also brings back what the worker has written since the last call."""
        ...

    @property
    def exit_code(self) -> int | None: ...

    def memory_bytes(self) -> int | None:
        """The most memory of the computer that the worker has had. None when unknown."""
        ...

    def end(self) -> bool:
        """Stop it with everything it has started. True when all of it is gone."""
        ...

    def leave(self) -> None:
        """Nobody looks any more. The worker goes on."""
        ...


class Place(Protocol):
    @property
    def has_a_queue(self) -> bool:
        """It takes all runs at once and decides itself which one starts."""
        ...

    def start(self, job: Job) -> Running:
        """Raises ComputeError."""
        ...

    def find(self, job: Job) -> Running | None:
        """The worker of this job, if it is still running from before."""
        ...


class ThisComputer:
    """Starts the worker with the Python of the add-on pack."""

    has_a_queue = False

    def __init__(
        self,
        packs: Callable[[PackKind, str], InstalledPack],
        environment: Callable[[], Mapping[str, str]],
        gpu: Callable[[], Gpu | None],
        *,
        command: Callable[[InstalledPack, Job], Sequence[str]] | None = None,
    ) -> None:
        """`command` replaces the worker, for tests."""
        self._packs = packs
        self._environment = environment
        self._gpu = gpu
        self._command = command or _command

    def start(self, job: Job) -> Worker:
        pack = self._packs(job.pack_kind, job.pack_version)
        code = job.run_dir / CODE
        if not code.is_file():
            code.write_bytes(worker_code(job.pack_kind))
        # Libraries keep copies of rows in their cache. It stays with the run.
        cache = job.run_dir / CACHE
        cache.mkdir(exist_ok=True)
        extra = dict(self._environment()) | {
            "HF_HOME": str(cache),
            "TORCH_HOME": str(cache),
            "XDG_CACHE_HOME": str(cache),
            "PATH": os.pathsep.join(system_path(pack.programs["python"].parent)),
        }
        gpu = self._gpu()
        if gpu and gpu.vendor is GpuVendor.NVIDIA:
            extra["CUDA_VISIBLE_DEVICES"] = gpu.id
        try:
            return Worker.start(
                self._command(pack, job),
                folder=job.run_dir,
                environment=clean_environment(extra),
                log=job.run_dir / LOG,
            )
        except OSError as error:
            raise ComputeError(
                f"The training software cannot be started ({error.strerror or 'unknown reason'}).",
                next_step="Open Compute, choose Add-on packs, then Repair.",
            ) from None

    def find(self, job: Job) -> Worker | None:
        return Worker.find(job.process)


def _command(pack: InstalledPack, job: Job) -> Sequence[str]:
    python, code = str(pack.programs["python"]), str(job.run_dir / CODE)
    teachers = [str(folder) for folder in job.teacher_dirs]
    return command_line(python, code, str(job.run_dir), str(job.model_dir), teachers)


def command_line(
    python: str, code: str, run: str, model: str, teachers: Sequence[str]
) -> Sequence[str]:
    """How a worker is started, here and on a server."""
    return [
        *(python, "-I", "-X", "utf8", "-u", code),
        *("--run-dir", run, "--model-dir", model),
        *(word for folder in teachers for word in ("--teacher-dir", folder)),
    ]

"""Where a run trains. This computer is one place, a GPU server is another."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from nx_engine.contracts.compute import ComputeError, Gpu, GpuVendor, InstalledPack, PackKind
from nx_engine.modules.compute.runs.code import worker_code
from nx_engine.modules.compute.runs.processes import Worker, clean_environment

LOG = "worker.log"
CODE = "worker.pyz"
CACHE = "cache"


@dataclass(frozen=True, slots=True, kw_only=True)
class Job:
    """What a place needs to know about a run."""

    run_id: str
    run_dir: Path
    model_dir: Path
    pack_kind: PackKind
    pack_version: str
    process: str | None = None


class Running(Protocol):
    """A worker that was started."""

    @property
    def key(self) -> str: ...

    @property
    def is_connected(self) -> bool:
        """False while the line to a server is down. The run goes on there."""
        ...

    def is_running(self) -> bool:
        """Also brings back what the worker has written since the last call."""
        ...

    @property
    def exit_code(self) -> int | None: ...

    def end(self) -> bool:
        """Stop it with everything it has started. True when all of it is gone."""
        ...


class Place(Protocol):
    def start(self, job: Job) -> Running:
        """Raises ComputeError."""
        ...

    def find(self, job: Job) -> Running | None:
        """The worker of this job, if it is still running from before."""
        ...


class ThisComputer:
    """Starts the worker with the Python of the add-on pack."""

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
            "PATH": os.pathsep.join(_system_path(pack)),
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
    return [
        str(pack.programs["python"]),
        *("-I", "-X", "utf8", "-u"),
        str(job.run_dir / CODE),
        *("--run-dir", str(job.run_dir)),
        *("--model-dir", str(job.model_dir)),
    ]


def _system_path(pack: InstalledPack) -> list[str]:
    """The pack first. The user's own Python and GPU tools must not be found by chance."""
    if os.name == "nt":
        root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        system = [rf"{root}\System32", root]
    else:
        system = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return [str(pack.programs["python"].parent), *system]

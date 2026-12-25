"""How much GPU memory is used and free, and how many training runs work or wait.

The numbers cover all projects, and name none of them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from nx_engine.contracts.compute import Compute, Gpu, TargetKind
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.serving import EndpointState, Serving
from nx_engine.contracts.training import RunState, Training
from nx_engine.core import registry
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.core.types import utc_now
from nx_engine.modules.security.console.watch import Answer, PartState

FRESH: Final = timedelta(seconds=25)
"""An older look at the GPU is repeated, so that a GPU that is gone shows up within a minute."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GpuSpace:
    name: str
    total_bytes: int | None
    """None when the driver does not say."""
    free_bytes: int | None

    @property
    def used_bytes(self) -> int | None:
        """By this app and by all other programs."""
        if self.total_bytes is None or self.free_bytes is None:
            return None
        return max(0, self.total_bytes - self.free_bytes)


@dataclass(frozen=True, slots=True, kw_only=True)
class Capacity:
    at: datetime
    gpus: Sequence[GpuSpace]
    runs_at_work: int | None
    """None when the module that knows it is switched off."""
    runs_waiting: int | None
    model_servers: int | None


class Gpus:
    """Asks for the GPUs, and remembers those that were there before."""

    def __init__(self) -> None:
        self.capacity: Capacity | None = None
        self._seen: dict[str, str] = {}

    def ask(self) -> Answer:
        compute = registry.get(Compute)
        report = compute.probe()
        if utc_now() - report.checked_at > FRESH:
            report = compute.probe(refresh=True)
        gpus = report.machine.gpus
        working, waiting = _runs()
        self.capacity = Capacity(
            at=report.checked_at,
            gpus=[
                GpuSpace(
                    name=gpu.name,
                    total_bytes=gpu.memory_total_bytes,
                    free_bytes=gpu.memory_free_bytes,
                )
                for gpu in gpus
            ],
            runs_at_work=working,
            runs_waiting=waiting,
            model_servers=_model_servers(),
        )
        silent = [
            target
            for target in compute.targets()
            if target.kind is not TargetKind.LOCAL and target.is_reachable is False
        ]
        if silent:
            return Answer(
                PartState.CARE,
                f"{count(len(silent), 'GPU server does', 'GPU servers do')} not answer.",
                "Open “Compute”. It says why for each server.",
            )
        return self._local(gpus)

    def _local(self, gpus: Sequence[Gpu]) -> Answer:
        gone = [name for number, name in self._seen.items() if number not in {it.id for it in gpus}]
        self._seen |= {gpu.id: gpu.name for gpu in gpus}
        if gone:
            return Answer(
                PartState.BROKEN,
                f"This GPU was there before and is gone: {', '.join(gone)}.",
                "Check the driver and the cable, then restart the computer. If you took the GPU out, "
                "restart the engine.",
            )
        if not gpus:
            return Answer(PartState.OFF, "This computer has no GPU that the app can use.")
        able = [gpu for gpu in gpus if gpu.can_train or gpu.can_serve]
        if not able:
            says = gpus[0].problem or "No GPU here can train a model or run one."
            return Answer(PartState.CARE, says, gpus[0].next_step)
        return Answer(PartState.WORKS, f"{count(len(able), 'GPU is', 'GPUs are')} ready.")


def _runs() -> tuple[int | None, int | None]:
    """The training runs that work, and those that wait."""
    try:
        projects, training = registry.get(Projects), registry.get(Training)
        states = Counter(
            run.state
            for project in projects.list_projects()
            for line in projects.list_lines(project.id)
            for run in training.list_runs(line.id)
        )
    except ModuleNotAvailableError:
        return None, None
    return states[RunState.RUNNING], states[RunState.QUEUED]


def _model_servers() -> int | None:
    try:
        found = registry.get(Serving).endpoints()
    except ModuleNotAvailableError:
        return None
    return sum(it.state is EndpointState.READY for it in found)


def count(number: int, one: str, many: str) -> str:
    return f"{number:,} {one if number == 1 else many}"

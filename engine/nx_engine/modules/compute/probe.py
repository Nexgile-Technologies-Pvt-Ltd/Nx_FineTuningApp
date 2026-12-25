"""Checks the computer, remembers the result, and says what has changed since."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nx_engine.contracts.compute import ComputeError, Gpu, Machine, ProbeReport
from nx_engine.modules.compute.detect import detect
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.settings import Settings
from nx_engine.modules.compute.system import System
from nx_engine.modules.compute.verdicts import choose_gpu, judge

_CHOSEN = "probe.chosen_gpu"
RECENT_SECONDS = 30.0
_LAST = "probe.last_machine"


class GpuNotFoundError(ComputeError):
    code = "compute.gpu_not_found"
    next_step = "Check the computer again, then choose a GPU that is in the list."


class Probe:
    def __init__(
        self,
        settings: Settings,
        folder: Path,
        *,
        system: Callable[[], System] = System,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`folder` is where models will be kept. Its drive is the one that is checked."""
        self._settings = settings
        self._folder = folder
        self._system = system
        self._now = now
        self._lock = threading.Lock()
        self._report: ProbeReport | None = None
        self._checked: float | None = None

    def report(self, *, refresh: bool = False) -> ProbeReport:
        with self._lock:
            if self._report is None or refresh:
                self._report = self._check()
            return self._report

    def recent(self) -> ProbeReport:
        """For an estimate: what is free changes with every other program."""
        with self._lock:
            old = self._checked is None or time.monotonic() - self._checked > RECENT_SECONDS
        return self.report(refresh=old)

    def find(self, gpu_id: str) -> Gpu:
        """Raises GpuNotFoundError."""
        for gpu in self.report().machine.gpus:
            if gpu.id == gpu_id:
                return gpu
        raise GpuNotFoundError("This GPU is not in the computer any more.")

    def choose(self, gpu_id: str | None) -> ProbeReport:
        """Use this GPU from now on. None goes back to the strongest one."""
        if gpu_id is not None:
            self.find(gpu_id)
        report = self.report()
        with self._lock:
            self._settings.put(_CHOSEN, gpu_id)
            self._report = self._judge(report.machine, report)
            return self._report

    def _check(self) -> ProbeReport:
        started = self._checked = time.monotonic()
        found = detect(self._system(), self._folder)
        previous = json.loads(self._settings.get(_LAST) or "null")
        remembered = _remember(found.machine)
        self._settings.put(_LAST, json.dumps(remembered))
        report = ProbeReport(
            machine=found.machine,
            chosen_gpu_id=None,
            chosen_by_user=False,
            verdicts=(),
            notes=found.notes,
            changes=tuple(_changes(previous, remembered)),
            checked_at=self._now(),
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return self._judge(found.machine, report)

    def _judge(self, machine: Machine, report: ProbeReport) -> ProbeReport:
        wanted = self._settings.get(_CHOSEN)
        gpu = choose_gpu(machine, wanted)
        is_there = gpu is not None and gpu.id == wanted
        lost = "The GPU you chose is not there, so the strongest one is used."
        notes = [note for note in report.notes if note != lost]
        if wanted and not is_there:
            notes.append(lost)
        return ProbeReport(
            machine=machine,
            chosen_gpu_id=gpu.id if gpu else None,
            chosen_by_user=is_there,
            verdicts=tuple(judge(machine, gpu)),
            notes=tuple(notes),
            changes=report.changes,
            checked_at=report.checked_at,
            duration_ms=report.duration_ms,
        )


def _remember(machine: Machine) -> dict[str, Any]:
    """What is compared next time. Free memory changes all the time, so it is left out."""
    return {
        "memory": machine.memory_total_bytes,
        "gpus": {
            gpu.id: {
                "name": gpu.name,
                "driver": gpu.driver_version,
                "memory": gpu.memory_total_bytes,
            }
            for gpu in machine.gpus
        },
    }


def _changes(before: Mapping[str, Any] | None, now: Mapping[str, Any]) -> list[str]:
    if before is None:
        return []
    old, new = before["gpus"], now["gpus"]
    found = [f"{old[i]['name']} is no longer there." for i in old if i not in new]
    found += [f"{new[i]['name']} is new." for i in new if i not in old]
    for i in new:
        if i in old and old[i]["driver"] != new[i]["driver"]:
            was, now_is = old[i]["driver"] or "unknown", new[i]["driver"] or "unknown"
            found.append(f"The driver of {new[i]['name']} changed from {was} to {now_is}.")
    a, b = before["memory"], now["memory"]
    # The system keeps a little for itself, and how much can differ between two starts.
    if a and b and abs(a - b) > a * 0.02:
        found.append(f"The memory changed from {text(a)} to {text(b)}.")
    return found


def for_support(report: ProbeReport, app_version: str) -> str:
    """A copy to send to support. It holds no names, folders or device numbers."""

    def gpu(number: int, item: Gpu) -> dict[str, Any]:
        values = asdict(item)
        values["id"] = f"gpu-{number}"
        return values

    machine = asdict(report.machine)
    machine["gpus"] = [gpu(n, g) for n, g in enumerate(report.machine.gpus, start=1)]
    ids: Sequence[str] = [g.id for g in report.machine.gpus]
    chosen = report.chosen_gpu_id
    copy = {
        "made_by": f"Nx FineTuningApp {app_version}",
        "checked_at": report.checked_at.isoformat(),
        "duration_ms": report.duration_ms,
        "machine": machine,
        "chosen_gpu": f"gpu-{ids.index(chosen) + 1}" if chosen in ids else None,
        "chosen_by_user": report.chosen_by_user,
        "notes": report.notes,
        "changes": report.changes,
        "verdicts": [asdict(verdict) for verdict in report.verdicts],
    }
    return json.dumps(copy, indent=2, ensure_ascii=False)

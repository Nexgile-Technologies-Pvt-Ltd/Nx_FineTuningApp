"""Starts programs of a pack for other modules, such as the model server."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from nx_engine.contracts.compute import InstalledPack, PackError, PackKind
from nx_engine.modules.compute.runs.processes import Worker, clean_environment, system_path


class Programs:
    def __init__(
        self,
        packs: Callable[[PackKind, str | None], InstalledPack],
        environment: Callable[[], Mapping[str, str]],
    ) -> None:
        self._packs = packs
        self._environment = environment
        self._running: dict[tuple[PackKind, str], list[tuple[str, Worker]]] = {}
        self._lock = threading.Lock()

    def start(
        self,
        kind: PackKind,
        program: str,
        arguments: Sequence[str],
        *,
        folder: Path,
        log: Path,
        used_by: str,
        environment: Mapping[str, str] | None = None,
    ) -> Worker:
        pack = self._packs(kind, None)
        if program not in pack.programs:
            raise PackError(f"The add-on pack has no program with the name “{program}”.")
        own = {"PATH": os.pathsep.join(system_path(pack.programs["python"].parent))}
        try:
            worker = Worker.start(
                [str(pack.programs[program]), *arguments],
                folder=folder,
                environment=clean_environment(
                    dict(self._environment()) | own | dict(environment or {})
                ),
                log=log,
            )
        except OSError as error:
            raise PackError(
                f"“{program}” cannot be started ({error.strerror or 'unknown reason'}).",
                next_step="Open Compute, choose Add-on packs, then Repair.",
            ) from None
        with self._lock:
            self._running.setdefault((kind, pack.version), []).append((used_by, worker))
        return worker

    def find(self, key: str) -> Worker | None:
        return Worker.find(key)

    def users_of(self, kind: PackKind, version: str) -> list[str]:
        """What runs with this version now."""
        with self._lock:
            entries = self._running.get((kind, version), [])
            entries[:] = [entry for entry in entries if entry[1].is_running()]
            return [used_by for used_by, _ in entries]

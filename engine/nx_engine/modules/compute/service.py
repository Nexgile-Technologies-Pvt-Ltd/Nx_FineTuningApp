"""What `compute` does: the check of the computer, add-on packs, estimates and runs."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from nx_engine import __version__
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    ComputeError,
    ComputeRun,
    Estimate,
    InstalledPack,
    Override,
    PackKind,
    PackStatus,
    ProbeReport,
    RunEvent,
    RunNotFoundError,
    RunSpec,
    Target,
    TargetKind,
    Workload,
)
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.core import db, registry
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manager import Packs
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.probe import Probe, for_support
from nx_engine.modules.compute.settings import SavedSettings


@dataclass(frozen=True, slots=True)
class Folders:
    packs: Path
    """Shared by all workspaces, because a pack has several GB."""
    runs: Path
    """Of the open workspace."""

    @classmethod
    def beside(cls, workspace_db: Path) -> Folders:
        """The layout in docs/architecture.md: <app data>/workspaces/<id>/workspace.db"""
        return cls(packs=workspace_db.parents[2] / "packs", runs=workspace_db.parent / "runs")


def is_development() -> bool:
    """True only when stand-ins are allowed, which is never so in a release."""
    return registry.current().source("") == "fake"


def create() -> ComputeService:
    """Return the implementation of this module's contract. The registry calls this once."""
    folders = Folders.beside(db.current().path)

    def security() -> Security:
        return registry.get(Security)

    probe = Probe(SavedSettings(db.session, db.read_session), folders.runs.parent)
    key = folders.packs / "development.key" if is_development() else None
    lists = PackLists(development_key=key)
    store = PackStore(
        folders.packs,
        lambda: security().egress.client(EgressPurpose.PACK_DOWNLOAD),
        lists.keys,
        probe=probe.report,
    )
    return ComputeService(probe, Packs(store, lists, probe.report, security), security)


class ComputeService:
    """The parts of this module behind one contract."""

    def __init__(self, probe: Probe, packs: Packs, security: Callable[[], Security]) -> None:
        self._probe = probe
        self._packs = packs
        self._security = security
        threading.Thread(target=packs.store.clean_up, name="pack-clean-up", daemon=True).start()

    # --- this computer ---

    def probe(self, *, refresh: bool = False) -> ProbeReport:
        return self._probe.report(refresh=refresh)

    def choose_gpu(self, gpu_id: str | None) -> ProbeReport:
        """Use this GPU for everything from now on. None means the strongest one."""
        gpu = self._probe.find(gpu_id) if gpu_id is not None else None
        self._security().audit.record(
            "compute.gpu_chosen", "gpu", gpu_id or "strongest", {"name": gpu.name if gpu else None}
        )
        return self._probe.choose(gpu_id)

    def support_copy(self) -> str:
        """The last check as text to send to support, without names and folders."""
        return for_support(self._probe.report(), __version__)

    # --- packs ---

    def packs(self) -> Sequence[PackStatus]:
        return self._packs.all()

    def install_pack(self, kind: PackKind, *, from_file: Path | None = None) -> PackStatus:
        return self._packs.install(kind, from_file=from_file)

    def cancel_pack(self, kind: PackKind) -> PackStatus:
        return self._packs.cancel(kind)

    def repair_pack(self, kind: PackKind, version: str) -> PackStatus:
        return self._packs.repair(kind, version)

    def remove_pack(self, kind: PackKind, version: str) -> PackStatus:
        return self._packs.remove(kind, version)

    def require_pack(self, kind: PackKind, version: str | None = None) -> InstalledPack:
        return self._packs.require(kind, version)

    # --- estimates and runs: E15.4 (#136) and the runner of E15.2 (#134) ---

    def estimate(self, run_spec: RunSpec | Workload, target_id: str = LOCAL_TARGET_ID) -> Estimate:
        raise ComputeError("Estimates are not built yet.")

    def submit(
        self,
        run_spec: RunSpec,
        target_id: str = LOCAL_TARGET_ID,
        *,
        run_id: str,
        run_dir: Path,
        model_dir: Path,
        override: Override | None = None,
    ) -> ComputeRun:
        raise ComputeError("Runs are not built yet.")

    def get_run(self, run_id: str) -> ComputeRun:
        raise RunNotFoundError(f"There is no run with the ID {run_id}.")

    def events(self, run_id: str, *, after: int = 0, limit: int = 1000) -> Sequence[RunEvent]:
        raise RunNotFoundError(f"There is no run with the ID {run_id}.")

    def pause(self, run_id: str) -> ComputeRun:
        raise RunNotFoundError(f"There is no run with the ID {run_id}.")

    def resume(self, run_id: str) -> ComputeRun:
        raise RunNotFoundError(f"There is no run with the ID {run_id}.")

    def cancel(self, run_id: str) -> ComputeRun:
        raise RunNotFoundError(f"There is no run with the ID {run_id}.")

    def targets(self) -> Sequence[Target]:
        report = self._probe.report()
        return (
            Target(
                id=LOCAL_TARGET_ID,
                kind=TargetKind.LOCAL,
                name="This computer",
                gpus=report.machine.gpus,
                is_reachable=True,
                checked_at=report.checked_at,
            ),
        )


def service() -> ComputeService:
    """The real service, for the routes of this module. They need more than the contract."""
    found = registry.get(Compute)
    if not isinstance(found, ComputeService):
        raise TypeError("The routes of `compute` need the real module.")
    return found

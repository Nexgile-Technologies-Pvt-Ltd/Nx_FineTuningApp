"""What `compute` does: the check of the computer, add-on packs, estimates and runs."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from nx_engine import __version__
from nx_engine.contracts import training
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    ComputeError,
    ComputeRun,
    Estimate,
    InstalledPack,
    Override,
    PackKind,
    PackProgram,
    PackStatus,
    ProbeReport,
    RunEvent,
    RunNotFoundError,
    RunSpec,
    RunSpecError,
    Target,
    TargetKind,
    TargetNotFoundError,
    Workload,
)
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.core import db, registry
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manager import Packs
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.probe import Probe, for_support
from nx_engine.modules.compute.programs import Programs
from nx_engine.modules.compute.runs.manager import Runs
from nx_engine.modules.compute.runs.places import ThisComputer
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
    # Bound to this workspace, because runs are followed in the background.
    database = db.current()
    runs: Runs
    packs = Packs(
        store,
        lists,
        probe.report,
        security,
        used_by=lambda kind, version: [
            *runs.users_of(kind, version),
            *programs.users_of(kind, version),
        ],
    )

    def environment() -> Mapping[str, str]:
        return security().egress.worker_environment()

    programs = Programs(packs.require, environment)
    here = ThisComputer(packs.require, environment, lambda: probe.report().chosen_gpu)
    runs = Runs(database.session, database.read_session, lambda target_id: here, security)
    return ComputeService(probe, packs, programs, runs, security)


def start() -> None:
    """The engine calls this when the workspace is open."""
    service().start()


def stop() -> None:
    """The engine calls this before the workspace closes."""
    service().stop()


class ComputeService:
    """The parts of this module behind one contract."""

    def __init__(
        self,
        probe: Probe,
        packs: Packs,
        programs: Programs,
        runs: Runs,
        security: Callable[[], Security],
    ) -> None:
        self._probe = probe
        self._packs = packs
        self._programs = programs
        self._runs = runs
        self._security = security

    def start(self) -> None:
        """Clean up what a cut-off installation left, and follow the runs that went on."""
        clean_up = self._packs.store.clean_up
        threading.Thread(target=clean_up, name="pack-clean-up", daemon=True).start()
        self._runs.pick_up()

    def stop(self) -> None:
        """Workers go on without the engine. An installation goes on at the next start."""
        self._packs.close()
        self._runs.close()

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

    def save_pack(self, kind: PackKind, target: Path) -> PackStatus:
        return self._packs.save(kind, target)

    def cancel_pack(self, kind: PackKind) -> PackStatus:
        return self._packs.cancel(kind)

    def repair_pack(self, kind: PackKind, version: str) -> PackStatus:
        return self._packs.repair(kind, version)

    def remove_pack(self, kind: PackKind, version: str) -> PackStatus:
        return self._packs.remove(kind, version)

    def require_pack(self, kind: PackKind, version: str | None = None) -> InstalledPack:
        return self._packs.require(kind, version)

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
    ) -> PackProgram:
        return self._programs.start(
            kind,
            program,
            arguments,
            folder=folder,
            log=log,
            used_by=used_by,
            environment=environment,
        )

    def find_program(self, key: str) -> PackProgram | None:
        return self._programs.find(key)

    # --- estimates: E15.4 (#136) ---

    def estimate(self, run_spec: RunSpec | Workload, target_id: str = LOCAL_TARGET_ID) -> Estimate:
        raise ComputeError("Estimates are not built yet.")

    # --- runs ---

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
        try:
            return self._runs.get(run_id)
        except RunNotFoundError:
            pass
        spec = _read(run_spec)
        kind = _pack_for(spec, target_id)
        if target_id != LOCAL_TARGET_ID:
            raise TargetNotFoundError(f"There is no computer or server with the ID {target_id}.")
        return self._runs.submit(
            run_id=run_id,
            name=spec.name,
            target_id=target_id,
            run_dir=run_dir,
            model_dir=model_dir,
            pack=self._packs.require(kind),
            override=override,
        )

    def get_run(self, run_id: str) -> ComputeRun:
        return self._runs.get(run_id)

    def events(self, run_id: str, *, after: int = 0, limit: int = 1000) -> Sequence[RunEvent]:
        return self._runs.events(run_id, after=after, limit=limit)

    def pause(self, run_id: str) -> ComputeRun:
        return self._runs.pause(run_id)

    def resume(self, run_id: str) -> ComputeRun:
        return self._runs.resume(run_id)

    def cancel(self, run_id: str) -> ComputeRun:
        return self._runs.cancel(run_id)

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


def _read(run_spec: RunSpec) -> training.RunSpec:
    try:
        return training.parse_run_spec(dict(run_spec))
    except training.RunFileError as error:
        raise RunSpecError(error.detail, next_step=error.next_step) from None


def _pack_for(spec: training.RunSpec, target_id: str) -> PackKind:
    """The software that the run needs. The kind of the target has to match the target."""
    kinds = training.TargetKind
    is_local = target_id == LOCAL_TARGET_ID
    if is_local == (spec.target.kind is kinds.SSH):
        place = "this computer" if is_local else "a GPU server"
        raise RunSpecError(
            f"The run file names the target “{spec.target.kind.value}”, but it was sent to {place}.",
            next_step="Choose the target again, so that both are the same.",
        )
    return PackKind.TRAINER_MLX if spec.target.kind is kinds.LOCAL_APPLE else PackKind.TRAINER


def service() -> ComputeService:
    """The real service, for the routes of this module. They need more than the contract."""
    found = registry.get(Compute)
    if not isinstance(found, ComputeService):
        raise TypeError("The routes of `compute` need the real module.")
    return found

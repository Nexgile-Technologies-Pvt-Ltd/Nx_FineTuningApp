"""What `compute` does: the check of the computer, add-on packs, estimates and runs."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from nx_engine import __version__
from nx_engine.contracts import training
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    TOPIC_RUN_PROGRESS,
    ClusterAddress,
    ClusterApi,
    Compute,
    ComputeRun,
    DoesNotFitError,
    Estimate,
    Gpu,
    InstalledPack,
    Override,
    PackKind,
    PackProgram,
    PackStatus,
    ProbeReport,
    RunEvent,
    RunNotFoundError,
    RunPriority,
    RunSpec,
    RunSpecError,
    Target,
    TargetKind,
    Workload,
)
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.core import db, events, host, registry
from nx_engine.core.types import utc_now
from nx_engine.modules.compute.cluster import service as cluster_module
from nx_engine.modules.compute.cluster import setup
from nx_engine.modules.compute.cluster.kube import open_cluster
from nx_engine.modules.compute.cluster.place import OnCluster
from nx_engine.modules.compute.cluster.service import RunNote
from nx_engine.modules.compute.cluster.setup import MaybeCluster
from nx_engine.modules.compute.detect import nvidia_use
from nx_engine.modules.compute.estimates.calculate import Calculator, Computer, unknown
from nx_engine.modules.compute.estimates.measured import PROCESSOR, Comparison, Measurements
from nx_engine.modules.compute.estimates.questions import Question, Reader
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manager import Packs
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.probe import Probe, for_support
from nx_engine.modules.compute.programs import Programs
from nx_engine.modules.compute.runs.manager import Runs
from nx_engine.modules.compute.runs.places import Place, ThisComputer
from nx_engine.modules.compute.servers.place import OnServer
from nx_engine.modules.compute.servers.saved import Servers
from nx_engine.modules.compute.settings import SavedSettings
from nx_engine.modules.compute.system import System

log = logging.getLogger(__name__)


def is_development() -> bool:
    """True only when stand-ins are allowed, which is never so in a release."""
    return registry.current().source("") == "fake"


def create() -> ComputeService:
    """Return the implementation of this module's contract. The registry calls this once."""
    folder = host.packs_dir()

    def security() -> Security:
        return registry.get(Security)

    probe = Probe(SavedSettings(db.session, db.read_session), host.runs_dir())
    key = folder / "development.key" if is_development() else None
    lists = PackLists(development_key=key)
    store = PackStore(
        folder,
        lambda: security().egress.client(EgressPurpose.PACK_DOWNLOAD),
        lists.keys,
        probe=probe.report,
    )
    # Bound to this workspace, because runs are followed in the background.
    database = db.current()
    runs: Runs
    servers = Servers(
        database.session,
        database.read_session,
        security,
        lists,
        store.downloads,
        reached=lambda server_id: runs.tidy(server_id),
    )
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
    measurements = Measurements(database.session, database.read_session)

    owners = setup.Owners()

    def notes(run_ids: Sequence[str]) -> Mapping[str, RunNote]:
        with security().identity.whole_server():
            return setup.notes(runs, measurements, owners, run_ids)

    cluster = setup.cluster(database, security, lists, store.downloads, notes)

    def place(target_id: str) -> Place:
        if target_id == LOCAL_TARGET_ID:
            return here
        if target_id == cluster_module.TARGET_ID:
            return OnCluster(cluster.require(), environment)
        return OnServer(servers.access(target_id), environment)

    runs = Runs(
        database.session,
        database.read_session,
        place,
        security,
        publish=tell,
        ended=measurements.measured,
    )
    reader = Reader(lambda: registry.get(Catalogue), lambda: registry.get(Datasets))
    calculator = Calculator(lambda: registry.get(Pricing), measurements.speed, utc_now)
    return ComputeService(
        probe, packs, programs, runs, servers, cluster, security, reader, calculator, measurements
    )


def tell(topic: str, data: Mapping[str, Any]) -> None:
    """For screens and other modules. A run goes on when nobody could be told."""
    latest = str(data["run_id"]) if topic == TOPIC_RUN_PROGRESS else None
    try:
        events.publish(topic, data, latest=latest)
    except Exception:
        log.exception("Nobody could be told about a run (%s)", topic)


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
        servers: Servers,
        cluster: MaybeCluster,
        security: Callable[[], Security],
        reader: Reader,
        calculator: Calculator,
        measurements: Measurements,
    ) -> None:
        self._probe = probe
        self._packs = packs
        self._programs = programs
        self._runs = runs
        self.servers = servers
        self.cluster = cluster
        self._security = security
        self._reader = reader
        self._calculator = calculator
        self._measurements = measurements

    def start(self) -> None:
        """Clean up what a cut-off installation left, and follow the runs that went on."""
        clean_up = self._packs.store.clean_up
        threading.Thread(target=clean_up, name="pack-clean-up", daemon=True).start()
        self._runs.pick_up()
        for server_id in self.servers.with_files():
            self._runs.tidy(server_id)

    def stop(self) -> None:
        """Workers go on without the engine. An installation goes on at the next start."""
        self._packs.close()
        self.servers.close()
        self._runs.close()
        self.cluster.close()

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

    def open_cluster(self, address: ClusterAddress, *, for_questions: bool = False) -> ClusterApi:
        return open_cluster(address, self._security, for_questions=for_questions)

    # --- estimates ---

    def estimate(self, run_spec: RunSpec | Workload, target_id: str = LOCAL_TARGET_ID) -> Estimate:
        if isinstance(run_spec, Workload):
            question: Question | None = self._reader.of_workload(run_spec)
        else:
            question = self._reader.of_run(_read(run_spec))
        return self._answer(question, self._computer(target_id))

    def _answer(self, question: Question | None, computer: Computer) -> Estimate:
        if question is None:
            return unknown(computer)
        return self._calculator.estimate(question, computer)

    def _computer(self, target_id: str) -> Computer:
        if target_id == cluster_module.TARGET_ID:
            machine = self.cluster.require().machine()
            return Computer(
                target_id=target_id, machine=machine, gpu=next(iter(machine.gpus), None)
            )
        if target_id != LOCAL_TARGET_ID:
            checked, gpu = self.servers.machine(target_id)
            return Computer(target_id=target_id, machine=checked.looked.machine, gpu=gpu)
        report = self._probe.recent()
        machine, gpu = report.machine, report.chosen_gpu
        at_work = self._runs.at_work(target_id)
        if at_work is not None:
            # A new run waits until this one has ended, and then its memory is free again.
            run_id, worker_bytes = at_work
            used = self._measurements.used_before(run_id)
            if gpu and gpu.memory_total_bytes and used is not None:
                gpu = replace(gpu, memory_free_bytes=gpu.memory_total_bytes - used)
            elif machine.memory_free_bytes and worker_bytes:
                free = machine.memory_free_bytes + worker_bytes
                machine = replace(machine, memory_free_bytes=free)
        return Computer(target_id=target_id, machine=machine, gpu=gpu)

    def comparisons(self) -> Sequence[Comparison]:
        """The estimates of earlier runs beside what was measured."""
        return self._measurements.report()

    # --- runs ---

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
        try:
            return self._runs.get(run_id)
        except RunNotFoundError:
            pass
        spec = _read(run_spec)
        kind = _pack_for(spec, target_id)
        computer = self._computer(target_id)
        in_cluster = target_id == cluster_module.TARGET_ID
        if target_id == LOCAL_TARGET_ID:
            pack = self._packs.require(kind)
        elif in_cluster:
            pack = self.cluster.require().pack()
        else:
            pack = self.servers.pack(target_id)
        # What was free a minute ago can be in use now.
        question = self._reader.of_run(spec, model_dir, teacher_dirs)
        estimate = self._answer(question, computer)
        if estimate.is_blocked and override is None:
            raise DoesNotFitError(estimate.headline, estimate=estimate)
        if question is not None:
            on_processor = spec.target.kind is training.TargetKind.LOCAL_CPU
            gpu = None if on_processor else computer.gpu
            self._measurements.expect(
                run_id,
                question,
                estimate,
                device=gpu.name if gpu else PROCESSOR,
                used_before=_used(gpu),
            )
        return self._runs.submit(
            run_id=run_id,
            name=spec.name,
            target_id=target_id,
            run_dir=run_dir,
            model_dir=model_dir,
            teacher_dirs=teacher_dirs,
            pack=pack,
            override=override if estimate.is_blocked else None,
            unit=setup.unit_of(run_id) if in_cluster else None,
        )

    def get_run(self, run_id: str) -> ComputeRun:
        return self._runs.get(run_id)

    def events(self, run_id: str, *, after: int = 0, limit: int = 1000) -> Sequence[RunEvent]:
        return self._runs.events(run_id, after=after, limit=limit)

    def gpu_use(self, gpu_id: str) -> float | None:
        return nvidia_use(System(), gpu_id)

    def set_priority(self, run_id: str, priority: RunPriority) -> ComputeRun:
        """Only a run in the queue of the cluster has use for it."""
        run = self._runs.set_priority(run_id, priority)
        if run.target_id == cluster_module.TARGET_ID:
            self.cluster.require().has_changed()
        return run

    def run_at_work(self, target_id: str = LOCAL_TARGET_ID) -> ComputeRun | None:
        if target_id == cluster_module.TARGET_ID:
            return None  # Many runs work there, and each has a GPU of its own.
        found = self._runs.at_work(target_id)
        return self._runs.get(found[0]) if found else None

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
            *self.servers.targets(),
            *self.cluster.targets(),
        )


def _read(run_spec: RunSpec) -> training.RunSpec:
    try:
        return training.parse_run_spec(dict(run_spec))
    except training.RunFileError as error:
        raise RunSpecError(error.detail, next_step=error.next_step) from None


def _used(gpu: Gpu | None) -> int | None:
    if gpu is None or gpu.memory_total_bytes is None or gpu.memory_free_bytes is None:
        return None
    return gpu.memory_total_bytes - gpu.memory_free_bytes


def _pack_for(spec: training.RunSpec, target_id: str) -> PackKind:
    """The software that the run needs. The kind of the target has to match the target."""
    kinds, kind = training.TargetKind, spec.target.kind
    if target_id == LOCAL_TARGET_ID:
        fits, place = kind not in training.ON_A_SERVER, "this computer"
    elif target_id == cluster_module.TARGET_ID:
        # Run files from before `cluster` existed name it as a saved target.
        fits, place = kind in training.ON_A_SERVER, "the cluster"
    else:
        fits, place = kind is kinds.SSH, "a GPU server"
    if not fits:
        raise RunSpecError(
            f"The run file names the target “{kind.value}”, but it was sent to {place}.",
            next_step="Choose the target again, so that both are the same.",
        )
    return PackKind.TRAINER_MLX if kind is kinds.LOCAL_APPLE else PackKind.TRAINER


def service() -> ComputeService:
    """The real service, for the routes of this module. They need more than the contract."""
    found = registry.get(Compute)
    if not isinstance(found, ComputeService):
        raise TypeError("The routes of `compute` need the real module.")
    return found

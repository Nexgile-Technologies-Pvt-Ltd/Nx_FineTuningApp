"""The cluster of the team server: its shares, its queue, and what one run needs of it."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

import sqlalchemy as sa

from nx_engine.contracts.compute import (
    ComputeError,
    InstalledPack,
    Machine,
    OperatingSystem,
    PackKind,
    RunPriority,
    Target,
    TargetKind,
    TargetUnreachableError,
)
from nx_engine.contracts.security import Security
from nx_engine.core.types import utc_now
from nx_engine.modules.compute.cluster import manifests, reasons
from nx_engine.modules.compute.cluster.kube import KUEUE, Kube, Thing
from nx_engine.modules.compute.cluster.line import Lines
from nx_engine.modules.compute.cluster.queues import (
    NO_UNIT,
    PRIORITY_LABEL,
    Queues,
    Share,
    settle,
    unit_key,
)
from nx_engine.modules.compute.cluster.settings import ClusterSettings
from nx_engine.modules.compute.cluster.view import Picture, RunView, Servers, View
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.models import ShareRow
from nx_engine.modules.compute.packs.download import Downloader
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manifest import Part, SignedManifest
from nx_engine.modules.compute.packs.progress import Work
from nx_engine.modules.compute.runs.places import Job, Waiting
from nx_engine.modules.compute.servers import software
from nx_engine.modules.compute.servers.link import Link
from nx_engine.modules.compute.settings import Sessions

log = logging.getLogger(__name__)

TARGET_ID = "cluster"
WATCH_SECONDS = 10.0
"""How often the app looks whether the pods that it talks to are still there (proposed)."""
NAME = "Cluster"


@dataclass(frozen=True, slots=True, kw_only=True)
class RunNote:
    """What the app itself knows about a run."""

    name: str
    unit: str
    priority: RunPriority
    seconds_left: float | None
    project_id: str | None = None


class RunNotes(Protocol):
    def __call__(self, run_ids: Sequence[str]) -> Mapping[str, RunNote]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class UnitShare:
    unit: str
    gpus: int
    """What an administrator gave it."""
    now: int
    """What counts at the moment. More than `gpus` while runs still use what was taken away,
    and less while another unit still uses what this one gets."""
    in_use: int
    waiting: int


@dataclass(frozen=True, slots=True, kw_only=True)
class QueuedRun:
    run_id: str
    project_id: str | None
    name: str
    unit: str
    priority: RunPriority
    created_at: datetime
    is_at_work: bool
    is_protected: bool
    interruptions: int
    place: int | None
    """1 is the next one of its unit. None for a run that has its GPU."""
    reason: str | None
    next_step: str | None
    expected_start: datetime | None
    expected_end: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Overview:
    gpus: int
    gpu_name: str | None
    in_use: int
    shared: int
    """GPUs that belong to no unit. Everybody can use them."""
    shares: Sequence[UnitShare]
    runs: Sequence[QueuedRun]
    note: str | None


class ShareError(ComputeError):
    code = "compute.cluster_share"
    status = 422
    next_step = "Give at most as many GPUs as the cluster has."


class Cluster:
    """For all threads."""

    def __init__(
        self,
        settings: ClusterSettings,
        kube: Kube,
        lines: Lines,
        session: Sessions,
        read_session: Sessions,
        security: Callable[[], Security],
        lists: PackLists,
        downloads: Downloader,
        notes: RunNotes,
        *,
        view: View | None = None,
    ) -> None:
        self._settings = settings
        self._kube = kube
        self._lines = lines
        self._session = session
        self._read_session = read_session
        self._security = security
        self._lists = lists
        self._downloads = _Loads(downloads)
        self._notes = notes
        self._view = view or View(settings, kube)
        self._queues = Queues(settings)
        self._lock = threading.RLock()
        self._last: _Look | None = None
        self._has_basics = False
        self._changed_at = float("-inf")
        self._watch: threading.Thread | None = None
        self._closing = threading.Event()
        self._jobs = f"/apis/batch/v1/namespaces/{settings.namespace}/jobs"
        self._secrets = f"/api/v1/namespaces/{settings.namespace}/secrets"
        self._local_queues = f"{KUEUE}/namespaces/{settings.namespace}/localqueues"

    def close(self) -> None:
        self._closing.set()
        self._downloads.close()
        self._lines.close()
        self._kube.close()

    # --- as a place for runs ---

    def target(self) -> Target:
        try:
            servers = self._view.servers()
            self._look()
        except ComputeError as error:
            return self.missing(error)
        if servers.gpu is None:
            return self._target(
                problem="The cluster has no GPU that runs can use.",
                next_step="Ask the administrator of the cluster whether its GPU servers are on, "
                "and whether `cluster.nodeSelector` fits them.",
            )
        return replace(self._target(), gpus=(servers.gpu,), is_reachable=True)

    @classmethod
    def missing(cls, problem: ComputeError) -> Target:
        """The cluster as a target that cannot be used now."""
        return cls._target(problem=problem.detail, next_step=problem.next_step)

    @staticmethod
    def _target(problem: str | None = None, next_step: str | None = None) -> Target:
        return Target(
            id=TARGET_ID,
            kind=TargetKind.CLUSTER,
            name=NAME,
            is_reachable=False,
            checked_at=utc_now(),
            problem=problem,
            next_step=next_step,
        )

    def machine(self) -> Machine:
        """What a run gets there. Raises ComputeError."""
        servers = self._view.servers()
        memory = _bytes(self._settings.memory)
        disk = _bytes(self._settings.disk)
        return Machine(
            os=OperatingSystem.LINUX,
            architecture=servers.architecture,
            memory_total_bytes=memory,
            memory_free_bytes=memory,
            disk_total_bytes=disk,
            disk_free_bytes=disk,
            gpus=(servers.gpu,) if servers.gpu else (),
        )

    def pack(self) -> InstalledPack:
        """The software that comes with each start of a run. Raises PackError."""
        version = self._offered().manifest.version
        return InstalledPack(kind=PackKind.TRAINER, version=version, root=Path())

    def _offered(self) -> SignedManifest:
        return software.offered(self._lists, self.machine())

    # --- the shares ---

    def overview(self) -> Overview:
        """Raises ComputeError when the cluster does not answer."""
        look = self._look()
        servers, picture, notes = look.servers, look.picture, look.notes
        used = picture.in_use()
        waiting = [run for run in picture.runs.values() if not run.has_gpus]
        wanted = self._wanted()
        units = {self._queues.names.queue(unit): unit for unit in wanted}
        for note in notes.values():
            units.setdefault(self._queues.names.queue(note.unit), note.unit)
        shares = [
            UnitShare(
                unit=unit,
                gpus=wanted.get(unit, 0),
                now=picture.shares.get(queue, Share(gpus=0)).gpus,
                in_use=used.get(queue, 0),
                waiting=sum(run.queue == queue for run in waiting),
            )
            for queue, unit in units.items()
        ]
        places: dict[str, int] = {}
        runs = []
        at_work = reasons.in_order([run for run in picture.runs.values() if run.has_gpus])
        for run in at_work + reasons.in_order(waiting):
            known = notes.get(run.run_id)
            if known is None:
                continue
            place = None
            if not run.has_gpus:
                place = places[run.queue] = places.get(run.queue, 0) + 1
            reason, next_step = look.why(run)
            is_waiting = not run.has_gpus or not any(pod.is_usable for pod in run.pods)
            runs.append(
                QueuedRun(
                    run_id=run.run_id,
                    project_id=known.project_id,
                    name=known.name,
                    unit=known.unit,
                    priority=known.priority,
                    created_at=run.created_at,
                    is_at_work=not is_waiting,
                    is_protected=reasons.wanted_class(run, known.priority) == "protected",
                    interruptions=run.interruptions,
                    place=place,
                    reason=reason if is_waiting else None,
                    next_step=next_step if is_waiting else None,
                    expected_start=_at(look.starts.get(run.run_id)) if not run.has_gpus else None,
                    expected_end=_at(known.seconds_left) if run.has_gpus else None,
                )
            )
        return Overview(
            gpus=servers.gpus,
            gpu_name=servers.gpu.name if servers.gpu else None,
            in_use=sum(used.values()),
            shared=max(0, servers.gpus - sum(wanted.values())),
            shares=sorted(shares, key=lambda share: unit_key(share.unit)),
            runs=runs,
            note=servers.note,
        )

    def give(self, unit: str, gpus: int) -> None:
        """Change the share of a unit. Runs that work now are not stopped by this."""
        unit = " ".join(unit.split())
        others = sum(n for name, n in self._wanted().items() if unit_key(name) != unit_key(unit))
        capacity = self._view.servers().gpus
        if gpus and others + gpus > capacity:
            raise ShareError(
                f"The cluster has {reasons.gpus(capacity)}, and the other units have {others} of them."
            )
        with self._session() as session:
            row = session.get(ShareRow, unit_key(unit))
            before = row.gpus if row else 0
            if row is None:
                session.add(
                    ShareRow(key=unit_key(unit), unit=unit, gpus=gpus, changed_at=utc_now())
                )
            else:
                row.gpus, row.changed_at = gpus, utc_now()
            self._security().audit.record(
                "compute.cluster_share_changed",
                "business_unit",
                unit,
                {"before": before, "gpus": gpus},
                session=session,
            )
        self.has_changed()
        self._look()

    def _wanted(self) -> dict[str, int]:
        with self._read_session() as session:
            return {row.unit: row.gpus for row in session.scalars(sa.select(ShareRow))}

    def _look(self) -> _Look:
        """The newest picture with what the app knows about it. The shares follow each new
        one."""
        with self._lock:
            changed_at = self._changed_at
        picture = self._view.picture(newer_than=changed_at)
        with self._lock:
            if self._last is None or self._last.picture is not picture:
                try:
                    self._settle(picture)
                except ComputeError as error:
                    # It has to work before a run can start, and then somebody hears of it.
                    log.warning("The shares of the cluster could not be set: %s", error.detail)
                    if not self._has_basics:
                        raise
                servers = self._view.servers()
                self._last = _Look.at(picture, self._notes(list(picture.runs)), servers)
            return self._last

    def has_changed(self) -> None:
        """Something is different now, so an older picture is of no use."""
        with self._lock:
            self._changed_at = self._view.now()

    def _settle(self, picture: Picture) -> None:
        """One step from the shares as they are to those that an administrator wants."""
        self._make_basics()
        names = self._queues.names
        wanted = self._wanted()
        used = picture.in_use()
        capacity = self._view.servers().gpus
        next_shares = settle(
            wanted,
            {
                unit: picture.shares[names.queue(unit)]
                for unit in wanted
                if names.queue(unit) in picture.shares
            },
            {unit: used.get(names.queue(unit), 0) for unit in wanted},
            capacity,
        )
        pool = max(0, capacity - sum(share.gpus for share in next_shares.values()))
        changes = [
            (unit, share, share.gpus - picture.shares[queue].gpus if queue in picture.shares else 1)
            for unit, share in next_shares.items()
            if (queue := names.queue(unit)) not in picture.shares or picture.shares[queue] != share
        ]
        # What becomes smaller first: otherwise more is promised for a moment than there is.
        if pool < picture.pool:
            self._set_pool(pool)
        for unit, share, _ in sorted(changes, key=lambda change: change[2]):
            self._set_queue(unit, share)
        if pool > picture.pool:
            self._set_pool(pool)
        if changes or pool != picture.pool:
            self.has_changed()

    def _make_basics(self) -> None:
        if self._has_basics:
            return
        for kind, thing in self._queues.basics():
            self._kube.apply(f"{KUEUE}/{kind}", thing)
        self._has_basics = True

    def _set_pool(self, gpus: int) -> None:
        self._kube.apply(f"{KUEUE}/cohorts", self._queues.pool(gpus))

    def _set_queue(self, unit: str, share: Share) -> None:
        self._kube.apply(f"{KUEUE}/clusterqueues", self._queues.cluster_queue(unit, share))
        self._kube.apply(self._local_queues, self._queues.local_queue(unit))

    # --- what one run needs (`place.Care`) ---

    @property
    def address(self) -> str:
        return self._settings.engine

    def make(self, job: Job, start: str) -> None:
        unit = job.unit or NO_UNIT
        queue = self._queues.names.queue(unit)
        if queue not in self._look().picture.shares:
            self._set_queue(unit, Share(gpus=0))
        thing = manifests.job(
            self._settings,
            run_id=job.run_id,
            start=start,
            unit=unit,
            priority=job.priority,
            interruptions=job.interruptions,
            certificate=self._lines.certificate,
        )
        made = self._kube.create(self._jobs, thing) or self._kube.get(self._job(job.run_id))
        if made is None or _start_of(made) != start:
            # An earlier job of this run is still being removed.
            self.remove(job.run_id)
            raise _BusyError("The cluster still tidies up after the last start of this run.")
        token = self._lines.token(job.run_id)
        self._kube.create(self._secrets, manifests.secret(job.run_id, token, made))
        self.has_changed()

    def look(self, run_id: str) -> RunView | None:
        look = self._look()
        run, note = look.picture.runs.get(run_id), look.notes.get(run_id)
        if run is not None and note is not None:
            wanted = reasons.wanted_class(run, note.priority)
            if wanted != run.priority:
                labels = {PRIORITY_LABEL: self._queues.names.priority(wanted)}
                self._kube.change(self._job(run_id), {"metadata": {"labels": labels}})
                self.has_changed()
        return run

    def why(self, run: RunView) -> Waiting:
        look = self._look()
        reason, next_step = look.why(run)
        return Waiting(
            reason,
            next_step,
            expected_start=_at(look.starts.get(run.run_id)) if not run.has_gpus else None,
            interruptions=run.interruptions,
        )

    def remove(self, run_id: str) -> None:
        self._kube.delete(self._job(run_id))
        self.has_changed()

    def connected_pods(self, run_id: str) -> set[str]:
        self._lines.open()
        return self._lines.pods(run_id)

    def open(self, run_id: str, pod: str, folder: str) -> Link:
        with self._lock:
            if self._watch is None:
                self._watch = threading.Thread(
                    target=self._watch_the_lines, name="cluster-watch", daemon=True
                )
                self._watch.start()
        return self._lines.link(run_id, pod, folder)

    def _watch_the_lines(self) -> None:
        """Whoever looks after a run may wait for an answer of its pod. When the server of this
        pod hangs, only Kubernetes notices it."""
        while not self._closing.wait(WATCH_SECONDS):
            if not (at_work := self._lines.at_work()):
                continue
            try:
                picture = self._look().picture
            except ComputeError:
                continue
            except Exception:
                log.exception("The lines to the pods could not be watched")
                continue
            for pod, run_id in at_work.items():
                run = picture.runs.get(run_id)
                known = next((one for one in run.pods if one.uid == pod), None) if run else None
                if known is None or known.is_silent or known.is_over:
                    self._lines.cut(pod)

    def send_away(self, run_id: str, pod: str) -> None:
        self._lines.send_away(run_id, pod)

    def python(self, link: Link) -> str:
        return software.python(link, "the cluster", self._offered().manifest.version)

    def install(self, link: Link) -> Iterator[str]:
        """The training software comes from this app, so the cluster needs no way outside."""
        manifest = self._offered().manifest
        if any(pack.version == manifest.version for pack in software.installed(link)):
            return
        size = text(manifest.download_size)
        yield from self._downloads.bring(manifest.parts)
        for done in software.sending(link, manifest, self._downloads.loader):
            yield f"Sending the training software to the cluster: {text(done)} of {size}"
        for done in software.unpacking(link, manifest, software.Unpacked()):
            yield f"Unpacking the training software in the cluster: {text(done)} of {size}"

    def _job(self, run_id: str) -> str:
        return f"{self._jobs}/{manifests.job_name(run_id)}"


@dataclass(frozen=True, slots=True, kw_only=True)
class _Look:
    """One picture, together with what the app itself knows about the runs in it."""

    picture: Picture
    notes: Mapping[str, RunNote]
    servers: Servers
    starts: Mapping[str, float | None]
    people: reasons.People

    @classmethod
    def at(cls, picture: Picture, notes: Mapping[str, RunNote], servers: Servers) -> _Look:
        units = {
            run.queue: notes[run.run_id].unit
            for run in picture.runs.values()
            if run.run_id in notes
        }
        left = {run_id: note.seconds_left for run_id, note in notes.items()}

        def name(run_id: str, for_run: str) -> str | None:
            other, mine = notes.get(run_id), notes.get(for_run)
            return other.name if other and mine and other.project_id == mine.project_id else None

        return cls(
            picture=picture,
            notes=notes,
            servers=servers,
            starts=reasons.starts(picture, left, servers.gpus),
            people=reasons.People(
                unit=lambda queue: units.get(queue, "Another unit"),
                run=name,
            ),
        )

    def why(self, run: RunView) -> tuple[str, str | None]:
        return reasons.why(run, self.picture, self.people, self.servers.gpus)


class _BusyError(TargetUnreachableError):
    """Not an end of the run: the next look tries again."""

    code = "compute.cluster_tidies_up"


class _Loads:
    """Loads the training software once for all runs that wait for it."""

    def __init__(self, loader: Downloader) -> None:
        self.loader = loader
        self._lock = threading.Lock()
        self._work: threading.Thread | None = None
        self._words = ""
        self._error: ComputeError | None = None
        self._closing = threading.Event()

    def close(self) -> None:
        self._closing.set()

    def bring(self, parts: Sequence[Part]) -> Iterator[str]:
        """Says about once a second how far it is."""
        while self.loader.missing_bytes(parts) and not self._closing.is_set():
            with self._lock:
                if self._error is not None:
                    error, self._error = self._error, None
                    raise error
                if self._work is None or not self._work.is_alive():
                    self._words = "Loading the training software"
                    self._work = threading.Thread(
                        target=self._load, args=(parts,), name="cluster-software", daemon=True
                    )
                    self._work.start()
            yield self._words
            self._work.join(1.0)

    def _load(self, parts: Sequence[Part]) -> None:
        def report(words: str, done: int, total: int) -> None:
            self._words = f"Loading the training software: {text(done)} of {text(total)}"

        try:
            self.loader.fetch(parts, Work(report, self._closing.is_set))
        except ComputeError as error:
            self._error = error
        except Exception:
            if not self._closing.is_set():
                log.exception("The training software for the cluster could not be loaded")
                self._error = ComputeError("The training software could not be loaded.")


def _start_of(job: Thing) -> str | None:
    found = (job["metadata"].get("annotations") or {}).get(manifests.START_NOTE)
    return str(found) if found else None


def _at(seconds: float | None) -> datetime | None:
    return utc_now() + timedelta(seconds=seconds) if seconds is not None else None


_UNITS = {"": 1, "k": 1000, "M": 1000**2, "G": 1000**3, "T": 1000**4, "P": 1000**5}
_BINARY = {"Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4, "Pi": 1024**5}


def _bytes(size: str) -> int:
    """A size as Kubernetes writes it, such as `32Gi`."""
    number = size.rstrip("kMGTPi")
    return round(float(number) * (_UNITS | _BINARY)[size[len(number) :]])

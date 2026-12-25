"""Downloads, copies and checks in the background, as jobs of the core.

The network is only open inside the engine, so the work itself runs in a thread here, and the job
watches it: `load` below starts the thread, says how far it is, and ends it when the user pauses or
cancels. What was loaded stays on the disk, so each new start goes on from there.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import Any, Protocol, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Catalogue, CatalogueError
from nx_engine.contracts.security import Audit, AuditCategory, AuditResult
from nx_engine.core import db, events, jobs, registry
from nx_engine.core.ids import new_id
from nx_engine.core.jobs import Job, JobState
from nx_engine.core.types import PageRequest
from nx_engine.modules.catalogue.models import TransferRow
from nx_engine.modules.catalogue.store import OpenSession
from nx_engine.modules.catalogue.weights.addresses import Addresses
from nx_engine.modules.catalogue.weights.choice import SourceFile
from nx_engine.modules.catalogue.weights.loading import Loaded, Loading, Work, missing_bytes
from nx_engine.modules.catalogue.weights.look import Record
from nx_engine.modules.catalogue.weights.problems import StoppedError
from nx_engine.modules.catalogue.weights.shelf import Shelf
from nx_engine.modules.catalogue.weights.source import Folder, Snapshot, Source

log = logging.getLogger(__name__)

KIND = "catalogue.load"
TOPIC_MODELS = "catalogue.models_changed"
"""For the screens. Its data names the model."""

LOOK_EVERY = 0.5
"""Seconds between two looks of a job at its work."""

LOOK_BACK = 50
"""How many of the last jobs the screens know."""

ENOUGH_FOR_A_SPEED = 20 * 1024 * 1024
"""Fewer bytes than this say little about the speed of the line (proposed)."""


class LoadKind(StrEnum):
    DOWNLOAD = "download"
    COPY = "copy"
    """From a folder of the user."""
    CHECK = "check"
    """Read every byte of a model that is here."""


class LoadStateError(CatalogueError):
    code = "catalogue.load_state"
    status = 409
    next_step = "Load the page again to see how far it is."


@dataclass(frozen=True, kw_only=True)
class Task:
    """What has to be done. The job keeps it as plain data."""

    model_id: str
    name: str
    kind: LoadKind
    revision: str | None
    """None for a folder: then the start of the digest of its weights becomes the revision."""

    came_from: str
    address_id: str | None = None
    repository: str | None = None
    folder: str | None = None
    files: tuple[SourceFile, ...] = ()
    record: Record | None = None
    """Set for the import of a model that is not in the installed catalogue."""

    approved_by: str | None = None
    """Who approved a licence that the app does not know."""

    @property
    def total(self) -> int:
        return sum(file.size or 0 for file in self.files)

    @cached_property
    def key(self) -> str:
        """The same for each start of the same work. It names the folder with the unfinished files."""
        if self.revision:
            return self.revision
        content = json.dumps([self.folder, [[file.name, file.size] for file in self.files]])
        return hashlib.sha256(content.encode()).hexdigest()

    def to_data(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "name": self.name,
            "kind": self.kind.value,
            "revision": self.revision,
            "came_from": self.came_from,
            "address_id": self.address_id,
            "repository": self.repository,
            "folder": self.folder,
            "files": [[f.name, f.size, f.sha256, f.git_id] for f in self.files],
            "record": self.record.to_json() if self.record else None,
            "approved_by": self.approved_by,
        }

    @classmethod
    def from_data(cls, data: dict[str, Any]) -> Task:
        return cls(
            **{
                **data,
                "kind": LoadKind(data["kind"]),
                "files": tuple(
                    SourceFile(name=name, size=size, sha256=sha256, git_id=git_id)
                    for name, size, sha256, git_id in data["files"]
                ),
                "record": Record.from_json(data["record"]) if data["record"] else None,
            }
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Problem:
    code: str
    detail: str
    next_step: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Load:
    """How far a download, a copy or a check is."""

    id: str
    """The ID of its job."""

    model_id: str
    name: str
    kind: LoadKind
    state: JobState
    is_stopping: bool
    is_import: bool
    came_from: str
    done_bytes: int
    total_bytes: int
    bytes_per_second: float | None
    is_cut_off: bool
    """The connection is away, and the app tries again by itself."""

    problem: Problem | None
    started_at: datetime
    ended_at: datetime | None

    @property
    def is_active(self) -> bool:
        return self.state in jobs.ACTIVE

    @property
    def seconds_left(self) -> float | None:
        if not self.bytes_per_second or self.state is not JobState.RUNNING:
            return None
        return max(self.total_bytes - self.done_bytes, 0) / self.bytes_per_second


@dataclass(eq=False)
class Running:
    """One thread at work. Several may wait for it: its job, and a run that needs the model."""

    work: Work = field(default_factory=Work)
    over: threading.Event = field(default_factory=threading.Event)
    error: Exception | None = None
    since: float = field(default_factory=time.monotonic)

    def speed(self) -> float | None:
        seconds = time.monotonic() - self.since
        return self.work.received / seconds if self.work.received and seconds > 1 else None

    def stop(self) -> None:
        self.work.stop.set()
        self.over.wait(30)

    def result(self) -> None:
        """Raises what went wrong."""
        if self.error is not None:
            raise self.error


def tell(model_id: str) -> None:
    """A model has come to this computer or has gone, so a list that is open reads itself again."""
    events.publish(TOPIC_MODELS, {"model_id": model_id})


class Jobs(Protocol):
    """The part of `core.jobs` that this file needs."""

    def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        title: str | None = None,
        screen_path: str | None = None,
    ) -> str: ...
    def get(self, job_id: str) -> Job: ...
    def find(self, page: PageRequest, *, kind: str | None = None) -> Any: ...
    def pause(self, job_id: str) -> Job: ...
    def resume(self, job_id: str) -> Job: ...
    def cancel(self, job_id: str) -> Job: ...
    def start_again(self, job_id: str) -> Job: ...


class Loads:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        shelf: Shelf,
        addresses: Addresses,
        audit: Audit,
        clock: Callable[[], datetime],
        is_here: Callable[[Task], bool],
        keep: Callable[[Task, Loaded, Path], Callable[[Session], None]],
        check: Callable[[Task, Work], None],
        jobs: Jobs = cast(Jobs, jobs),  # noqa: B008 - the module itself
    ) -> None:
        """`is_here` says whether nothing has to be done. `keep` puts a complete model on the shelf
        and returns what has to be saved with it. `check` reads all files of a model."""
        self._session = session
        self._read = read_session
        self._shelf = shelf
        self._addresses = addresses
        self._audit = audit
        self._clock = clock
        self._is_here = is_here
        self._keep = keep
        self._check = check
        self._jobs = jobs
        self._running: dict[str, Running] = {}
        self._lock = threading.Lock()
        self.wait: Callable[[float], None] | None = None
        """For tests: how to wait before the next try."""

    # --- reading -----------------------------------------------------------

    def get(self, load_id: str) -> Load:
        return self._load(self._jobs.get(load_id))

    def newest(self) -> dict[str, Load]:
        """The last load of each model, whatever became of it."""
        found: dict[str, Load] = {}
        for job in self._jobs.find(PageRequest(limit=LOOK_BACK), kind=KIND).items:
            if job.payload["model_id"] not in found:
                found[job.payload["model_id"]] = self._load(job)
        return found

    def latest(self, model_id: str) -> Load | None:
        for job in self._jobs.find(PageRequest(limit=LOOK_BACK), kind=KIND).items:
            if job.payload["model_id"] == model_id:
                return self._load(job)
        return None

    def open(self) -> list[Load]:
        """Every load that runs, waits, or can go on."""
        return [load for load in self.newest().values() if load.is_active or self.can_go_on(load)]

    def can_go_on(self, load: Load) -> bool:
        """Whether a load failed and its files are still there."""
        if load.state is not JobState.FAILED or load.kind is LoadKind.CHECK:
            return False
        return self.part(self.task(load.id)).is_dir()

    def task(self, load_id: str) -> Task:
        return Task.from_data(self._jobs.get(load_id).payload)

    def part(self, task: Task) -> Path:
        return self._shelf.unfinished(task.model_id, task.key)

    def missing(self, task: Task) -> int:
        """How many bytes still have to come."""
        part = self.part(task)
        finished = self._shelf.place(task.model_id, task.key)
        return missing_bytes(part if part.exists() else finished, task.files)

    def usual_speed(self) -> float | None:
        """Bytes in a second, from the last downloads on this computer."""
        query = select(TransferRow).order_by(TransferRow.id.desc()).limit(3)
        with self._read() as session:
            found = [(row.received_bytes, row.seconds) for row in session.scalars(query)]
        seconds = sum(seconds for _, seconds in found)
        return sum(size for size, _ in found) / seconds if seconds else None

    def _load(self, job: Job) -> Load:
        task = Task.from_data(job.payload)
        running = self._running.get(_name(task))
        speed: float | None = None
        is_cut_off = False
        if running and not running.over.is_set() and job.state is JobState.RUNNING:
            done, total = running.work.done, running.work.total
            is_cut_off = running.work.is_cut_off
            speed = None if is_cut_off else running.speed()
        elif job.state is JobState.SUCCEEDED:
            done = total = task.total
        else:
            done, total = 0, task.total
            if task.kind is not LoadKind.CHECK:
                done = total - self.missing(task)
        problem = None
        if job.reason is not None:
            problem = Problem(code=job.code or "", detail=job.reason, next_step=job.next_step or "")
        return Load(
            id=job.id,
            model_id=task.model_id,
            name=task.name,
            kind=task.kind,
            state=job.state,
            is_stopping=job.stopping is not None,
            is_import=task.record is not None,
            came_from=task.came_from,
            done_bytes=min(done, total),
            total_bytes=total,
            bytes_per_second=speed,
            is_cut_off=is_cut_off,
            problem=problem,
            started_at=job.created_at,
            ended_at=job.finished_at,
        )

    # --- what the user asks for ---------------------------------------------

    def start(self, task: Task) -> Load:
        """Start it, or go on with the same one. A second click changes nothing."""
        with self._lock:
            before = self.latest(task.model_id)
            if before and before.is_active:
                if before.kind is not task.kind or self.task(before.id).key != task.key:
                    raise LoadStateError(
                        f"The app is already working on {task.name}.",
                        next_step="Wait until it has ended, or cancel it.",
                    )
                return self.go_on(before.id)
            with self._session() as session:
                self._note(task, AuditResult.STARTED, session)
                job_id = self._jobs.submit(
                    KIND,
                    task.to_data(),
                    title=f"{_TITLES[task.kind]} {task.name}",
                    screen_path="/catalogue/import"
                    if task.record
                    else f"/catalogue/models/{task.model_id}",
                )
        return self.get(job_id)

    def go_on(self, load_id: str) -> Load:
        load = self.get(load_id)
        if load.state is JobState.PAUSED or load.is_stopping:
            return self._load(self._jobs.resume(load_id))
        if load.state in (JobState.FAILED, JobState.CANCELLED):
            with self._session() as session:
                self._note(self.task(load_id), AuditResult.STARTED, session)
                self._jobs.start_again(load_id)
        return self.get(load_id)

    def pause(self, load_id: str) -> Load:
        """Stop, and keep what was loaded."""
        return self._load(self._jobs.pause(load_id))

    def cancel(self, load_id: str) -> Load:
        """Stop, and delete what was loaded."""
        load = self._load(self._jobs.cancel(load_id))
        if load.state is JobState.FAILED:
            self.drop(self.task(load_id))
        return self.get(load_id)

    def ended(self, job: Job) -> None:
        """The core calls this when a job is over, in the session that saves its state."""
        task = Task.from_data(job.payload)
        with self._session() as session:
            self._note(task, _RESULTS[job.state], session, job.code)
        if job.state is JobState.CANCELLED:
            db.after_commit(lambda: self.drop(task))

    def drop(self, task: Task) -> None:
        """Stop the work, and delete its unfinished files."""
        if running := self._running.get(_name(task)):
            running.stop()
        if task.kind is not LoadKind.CHECK:
            self._shelf.drop_unfinished(task.model_id, task.key)

    def close(self) -> None:
        """Called before the workspace closes."""
        for running in list(self._running.values()):
            running.stop()

    # --- the work itself ---------------------------------------------------

    def begin(self, task: Task) -> tuple[Running, bool]:
        """Do this in a thread. Returns the one that is there already, and False, when there is."""
        with self._lock:
            before = self._running.get(_name(task))
            if before and not before.over.is_set():
                return before, False
            running = self._running[_name(task)] = Running()
            running.work.total = task.total
            name = f"load-{task.model_id}"
            threading.Thread(target=self._run, args=(task, running), name=name, daemon=True).start()
            return running, True

    def running(self, task: Task) -> Running:
        return self._running[_name(task)]

    def _run(self, task: Task, running: Running) -> None:
        try:
            if task.kind is LoadKind.CHECK:
                self._check(task, running.work)
            elif not self._is_here(task):
                self._bring(task, running.work)
        except Exception as error:
            if not isinstance(error, StoppedError):
                log.warning("Loading %s failed", task.model_id, exc_info=True)
            running.error = error
        finally:
            try:
                self._remember_speed(task, running)
            except Exception:
                log.exception("The speed of a download could not be saved")
            running.over.set()

    def _bring(self, task: Task, work: Work) -> None:
        part = self.part(task)
        # Files of a damaged model that are still right do not have to come again.
        self._shelf.take_back(task.model_id, task.key, task.name)
        part.mkdir(parents=True, exist_ok=True)
        loading = Loading(self._source(task), task.files, part, work, self.wait)
        save = self._keep(task, loading.run(), part)
        with self._session() as session:
            save(session)
        tell(task.model_id)

    def _source(self, task: Task) -> Source:
        if task.folder is not None:
            return Folder(path=Path(task.folder), files=task.files)
        assert task.repository is not None and task.revision is not None
        hub = self._addresses.hub(self._addresses.get(task.address_id))
        return Snapshot(hub=hub, repository=task.repository, commit=task.revision, files=task.files)

    def _remember_speed(self, task: Task, running: Running) -> None:
        received = running.work.received
        if task.kind is not LoadKind.DOWNLOAD or received < ENOUGH_FOR_A_SPEED:
            return
        with self._session() as session:
            session.add(
                TransferRow(
                    id=new_id(),
                    model_id=task.model_id,
                    received_bytes=received,
                    seconds=time.monotonic() - running.since,
                    ended_at=self._clock(),
                )
            )

    def _note(
        self,
        task: Task,
        result: AuditResult,
        session: Session,
        reason_code: str | None = None,
    ) -> None:
        self._audit.record(
            _ACTIONS[task.kind],
            "model",
            task.model_id,
            {
                "source": task.came_from[:300],
                "revision": task.revision,
                "byte_count": task.total,
                **({"reason_code": reason_code} if reason_code else {}),
            },
            category=AuditCategory.JOB,
            result=result,
            session=session,
        )


def _name(task: Task) -> str:
    """What tells two pieces of work apart."""
    return f"{task.model_id}/{'check' if task.kind is LoadKind.CHECK else task.key}"


_TITLES = {LoadKind.DOWNLOAD: "Download", LoadKind.COPY: "Copy", LoadKind.CHECK: "Check"}
_ACTIONS = {
    LoadKind.DOWNLOAD: "catalogue.model_downloaded",
    LoadKind.COPY: "catalogue.model_copied",
    LoadKind.CHECK: "catalogue.model_checked",
}
_RESULTS = {
    JobState.SUCCEEDED: AuditResult.SUCCEEDED,
    JobState.FAILED: AuditResult.FAILED,
    JobState.CANCELLED: AuditResult.CANCELLED,
}


# --- the job ---------------------------------------------------------------------------------------


def _loads() -> Loads:
    """The one that belongs to the open workspace."""
    return cast(Loads, cast(Any, registry.get(Catalogue)).files.loads)


def _on_end(job: Job) -> None:
    _loads().ended(job)


@jobs.handler(
    KIND,
    title="Load a model",
    resumable=True,
    retries=2,
    time_limit=timedelta(days=7),
    parallel=2,
    on_end=_on_end,
)
def load(job: jobs.Running, payload: dict[str, Any]) -> None:
    job.in_engine(_begin, payload)
    while True:
        done, total, is_over = job.in_engine(_how_far, payload)
        job.progress(done, total)
        if job.stopping:
            job.in_engine(_stop, payload)
            job.save(None)  # the job ends here, or goes on when the user has changed their mind
            job.in_engine(_begin, payload)
        elif is_over:
            try:
                return job.in_engine(_result, payload)
            except StoppedError:  # by somebody who does not know about this job
                job.in_engine(_begin, payload)
        time.sleep(LOOK_EVERY)


def _begin(payload: dict[str, Any]) -> None:
    _loads().begin(Task.from_data(payload))


def _how_far(payload: dict[str, Any]) -> tuple[int, int, bool]:
    running = _loads().running(Task.from_data(payload))
    is_over = running.over.is_set()
    return running.work.done, running.work.total, is_over


def _stop(payload: dict[str, Any]) -> None:
    _loads().running(Task.from_data(payload)).stop()


def _result(payload: dict[str, Any]) -> None:
    _loads().running(Task.from_data(payload)).result()

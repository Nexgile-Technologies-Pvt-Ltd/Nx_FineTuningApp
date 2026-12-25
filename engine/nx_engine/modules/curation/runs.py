"""Slow work, such as checking all documents, as jobs of `core.jobs`.

Every step of this work needs the database, and a job runs in a process without one (see
`docs/decisions/E01.6.md`). So the job calls `do_work` in the engine, asks how far it is,
and tells it to stop. Finished documents are saved one after the other and never done
twice, so a job can be paused and goes on after a restart.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from enum import StrEnum
from typing import Any, cast

from nx_engine.core import jobs, registry
from nx_engine.core.errors import ConflictError, NotFoundError
from nx_engine.core.types import PageRequest


class RunKind(StrEnum):
    #: Look for personal data in every document.
    PRIVACY = "privacy"
    #: Sort every document into a category.
    CLASSIFY = "classify"
    #: Ask a model for a list of categories.
    SUGGEST = "suggest"
    #: Look for copies.
    DUPLICATES = "duplicates"
    #: Read dates, areas and version numbers.
    VERSIONS = "versions"
    #: Cut documents into chunks.
    CHUNKS = "chunks"
    #: Delete the originals of documents that are cut.
    ORIGINALS = "originals"
    #: Check, sort and cut the documents that are new or have changed.
    UPDATE = "update"
    #: Ask a model for the terms of the concept map.
    MAP_DRAFT = "map_draft"
    #: Find the concept map in the chunks.
    MAP_LOOK = "map_look"
    #: Count what model lines have for each term of the map, and compare their answers.
    MAP_LINES = "map_lines"

    @property
    def job(self) -> str:
        """The kind of the job that does it."""
        return f"curation.{self}"


#: What the list of jobs calls each kind, and the tab that shows it.
TITLES: Mapping[RunKind, tuple[str, str]] = {
    RunKind.PRIVACY: ("Check documents for personal data", "privacy"),
    RunKind.CLASSIFY: ("Sort documents into categories", "categories"),
    RunKind.SUGGEST: ("Suggest a list of categories", "categories"),
    RunKind.DUPLICATES: ("Look for duplicates", "duplicates"),
    RunKind.VERSIONS: ("Look for old versions", "versions"),
    RunKind.CHUNKS: ("Cut documents into chunks", "chunks"),
    RunKind.ORIGINALS: ("Delete originals after redaction", "privacy"),
    RunKind.UPDATE: ("Bring changed documents up to date", "chunks"),
    RunKind.MAP_DRAFT: ("Draft the concept map", "map"),
    RunKind.MAP_LOOK: ("Look for the terms of the concept map", "map"),
    RunKind.MAP_LINES: ("Compare the concept map with datasets", "coverage"),
}

LOOK_EVERY = 0.3
"""Seconds between two looks at the work."""


class Cancelled(Exception):
    """The user stopped the run."""


class Progress:
    """Handed to the work, so that it can report and stop."""

    def __init__(self) -> None:
        self.done = 0
        self.total = 0
        #: What to tell the user at the end, such as how many documents are on hold.
        self.counts: Counter[str] = Counter()
        self._stop = threading.Event()
        self._on_stop: list[Callable[[], None]] = []

    def step(self, count: int = 1) -> None:
        """Count finished work. Raises `Cancelled` when the user stopped the run."""
        self.done += count
        self.check()

    def check(self) -> None:
        if self._stop.is_set() or jobs.asked_to_stop():
            raise Cancelled

    def part(self, after_step: Callable[[Progress], None] | None = None) -> Progress:
        """For one of several steps. It counts for itself, and stops together with the whole."""
        return _Part(self, after_step)

    def on_stop(self, callback: Callable[[], None]) -> None:
        """Call this when the user stops the run, for example to close a call to a model."""
        self._on_stop.append(callback)

    def stop(self) -> None:
        if not self._stop.is_set():
            self._stop.set()
            for callback in self._on_stop:
                callback()


class _Part(Progress):
    def __init__(self, whole: Progress, after_step: Callable[[Progress], None] | None) -> None:
        super().__init__()
        self._stop, self._on_stop = whole._stop, whole._on_stop
        self._after_step = after_step

    def step(self, count: int = 1) -> None:
        if self._after_step:
            self._after_step(self)
        super().step(count)


type Work = Callable[[str, Progress], None]
"""Does the work for one project."""


class Runs:
    """Starts and finds runs. Each kind runs once at a time in a project."""

    def __init__(self, work: Mapping[RunKind, Work]) -> None:
        self.work = dict(work)
        self._live: dict[str, Progress] = {}
        self._starting = threading.Lock()
        self._busy = {kind: threading.Lock() for kind in RunKind}

    def start(self, kind: RunKind, project_id: str) -> jobs.Job:
        with self._starting:
            self.refuse_while_active(kind, project_id)
            path = f"/curation?tab={TITLES[kind][1]}&project={project_id}"
            job_id = jobs.submit(kind.job, {"kind": kind}, project_id, screen_path=path)
        return jobs.get(job_id)

    def refuse_while_active(self, kind: RunKind, project_id: str) -> None:
        latest = self.latest(kind, project_id)
        if latest is not None and latest.state in jobs.ACTIVE:
            raise ConflictError(
                "This work is already running.",
                next_step="Wait until it ends, or stop it first.",
                code="curation.run_busy",
            )

    def get(self, run_id: str) -> jobs.Job:
        job = jobs.get(run_id)
        if not job.kind.startswith("curation."):
            raise NotFoundError(
                "This run is not known.", next_step="Start it again.", code="curation.run_not_found"
            )
        return job

    def latest(self, kind: RunKind, project_id: str) -> jobs.Job | None:
        found = jobs.find(PageRequest(limit=1), project_id=project_id, kind=kind.job)
        return next(iter(found.items), None)

    def now(self, kind: RunKind, project_id: str, run_id: str = "") -> Progress:
        """Do the work here and now. Raises `Cancelled` when somebody stopped it."""
        progress = Progress()
        self._live[run_id] = progress
        try:
            self.do(kind, project_id, progress)
        finally:
            self._live.pop(run_id, None)
        return progress

    def do(self, kind: RunKind, project_id: str, progress: Progress) -> None:
        # After a stop by force, the last step of the run before may take a moment longer.
        with self._busy[kind]:
            progress.check()
            self.work[kind](project_id, progress)

    def how_far(self, run_id: str) -> tuple[int, int]:
        progress = self._live.get(run_id)
        return (0, 0) if progress is None else (progress.done, progress.total)

    def stop(self, run_id: str) -> None:
        """Stop after the document that is being worked on. Finished work stays."""
        progress = self._live.get(run_id)
        if progress is not None:
            progress.stop()


# ---- In the engine ---------------------------------------------------------------------


def _runs() -> Runs:
    from nx_engine.contracts.curation import Curation

    from .service import CurationService

    return cast(CurationService, registry.get(Curation)).runs


def do_work(run_id: str, kind: str, project_id: str) -> tuple[int, int, dict[str, int]] | None:
    """Returns how much was done and what to tell the user, or None when somebody stopped it."""
    try:
        progress = _runs().now(RunKind(kind), project_id, run_id)
    except Cancelled:
        return None
    return progress.done, progress.total, dict(progress.counts)


def how_far(run_id: str) -> tuple[int, int]:
    return _runs().how_far(run_id)


def stop_work(run_id: str) -> None:
    _runs().stop(run_id)


def _ended(job: jobs.Job) -> None:
    # Also when the process of the job was ended by force and could not say so itself.
    stop_work(job.id)


# ---- In the process of the job ---------------------------------------------------------


def follow(job: jobs.Running, payload: dict[str, Any]) -> dict[str, int]:
    """Let the engine do the work, and say how far it is."""
    assert job.project_id
    while True:
        with ThreadPoolExecutor(1) as helper:
            work = helper.submit(job.in_engine, do_work, job.id, payload["kind"], job.project_id)
            try:
                while not wait([work], LOOK_EVERY).done:
                    if job.stopping:
                        job.in_engine(stop_work, job.id)
                    else:
                        job.progress(*job.in_engine(how_far, job.id))
            finally:  # a cancelled job leaves the loop at its next call
                job.in_engine(stop_work, job.id)
        result = work.result()
        if result is not None:
            done, total, counts = result
            job.progress(done, total)
            return counts
        # The job ends here, or goes on when the user has changed their mind.
        job.save(None)


for _kind, (_title, _) in TITLES.items():
    jobs.handler(
        _kind.job, title=_title, resumable=True, time_limit=timedelta(days=7), on_end=_ended
    )(follow)

"""Slow work in the background, with progress, cancel and a clear end.

`core.jobs` (#28) will take this over. Until then one thread does the work inside the
engine. What a run has finished is saved step by step, so a run that stopped can simply
be started again.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

import sqlalchemy as sa

from nx_engine.core import db
from nx_engine.core.errors import ConflictError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .models import RunRow

log = logging.getLogger(__name__)


class RunKind(StrEnum):
    #: Look for personal data in every document.
    PRIVACY = "privacy"
    #: Sort every document into a category.
    CLASSIFY = "classify"
    #: Ask a model for a list of categories.
    SUGGEST = "suggest"
    #: Look for copies.
    DUPLICATES = "duplicates"
    #: Cut documents into chunks.
    CHUNKS = "chunks"


class RunState(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Cancelled(Exception):
    """The user stopped the run."""


@dataclass
class Progress:
    """Handed to the work, so that it can report and stop."""

    done: int = 0
    total: int = 0
    #: What to tell the user at the end, such as how many documents are on hold.
    counts: Counter[str] = field(default_factory=Counter)
    _stop: threading.Event = field(default_factory=threading.Event)
    _on_stop: list[Callable[[], None]] = field(default_factory=list)

    def step(self, count: int = 1) -> None:
        """Count finished work. Raises `Cancelled` when the user stopped the run."""
        self.done += count
        self.check()

    def check(self) -> None:
        if self._stop.is_set():
            raise Cancelled

    def on_stop(self, callback: Callable[[], None]) -> None:
        """Call this when the user stops the run, for example to close a call to a model."""
        self._on_stop.append(callback)

    def stop(self) -> None:
        self._stop.set()
        for callback in self._on_stop:
            callback()


type Work = Callable[[Progress], None]


class Runs:
    """Starts, watches and stops runs. Each kind runs once at a time in a project."""

    def __init__(self) -> None:
        self._live: dict[str, Progress] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    def start(self, kind: RunKind, project_id: str, work: Work) -> RunRow:
        with self._lock:
            running = self.latest(kind, project_id)
            if running is not None and running.state == RunState.RUNNING:
                raise ConflictError(
                    "This work is already running.",
                    next_step="Wait until it ends, or stop it first.",
                    code="curation.run_busy",
                )
            row = RunRow(
                id=new_id(),
                project_id=project_id,
                kind=kind,
                state=RunState.RUNNING,
                done=0,
                total=0,
                result={},
                error=None,
                error_next_step=None,
                started_at=utc_now(),
                finished_at=None,
            )
            progress = Progress()
            self._live[row.id] = progress
            try:
                with db.session() as session:
                    session.add(row)
            except BaseException:
                del self._live[row.id]
                raise
            thread = threading.Thread(
                target=self._run,
                args=(row.id, work, progress),
                name=f"curation-{kind}",
                daemon=True,
            )
            self._threads[row.id] = thread
            thread.start()
        return row

    def get(self, run_id: str) -> RunRow:
        with db.read_session() as session:
            row = session.get(RunRow, run_id)
        if row is None:
            raise NotFoundError(
                "This run is not known.", next_step="Start it again.", code="curation.run_not_found"
            )
        return self._now(row)

    def latest(self, kind: RunKind, project_id: str) -> RunRow | None:
        query = (
            sa.select(RunRow)
            .where(RunRow.project_id == project_id, RunRow.kind == kind)
            .order_by(RunRow.id.desc())
            .limit(1)
        )
        with db.read_session() as session:
            row = session.scalar(query)
        return None if row is None else self._now(row)

    def cancel(self, run_id: str) -> RunRow:
        """Stop after the document that is being worked on. Finished work stays."""
        progress = self._live.get(run_id)
        if progress is not None:
            progress.stop()
        return self.get(run_id)

    def wait(self, run_id: str, seconds: float = 30) -> RunRow:
        """Wait for the end. For tests, and for work that builds on a run."""
        thread = self._threads.get(run_id)
        if thread is not None:
            thread.join(seconds)
        return self.get(run_id)

    def _now(self, row: RunRow) -> RunRow:
        """The row with the progress of this moment."""
        if row.state != RunState.RUNNING:
            return row
        progress = self._live.get(row.id)
        if progress is not None:
            row.done, row.total = progress.done, progress.total
            return row
        # The engine ended while it ran. Read it again, in case it ended just now.
        with db.session() as session:
            stored = session.get_one(RunRow, row.id)
            if stored.state == RunState.RUNNING:
                stored.state = RunState.FAILED
                stored.error = "The app was closed before this work was finished."
                stored.error_next_step = "Start it again. Finished documents are not done twice."
                stored.finished_at = utc_now()
        return stored

    def _run(self, run_id: str, work: Work, progress: Progress) -> None:
        state, error, next_step = RunState.SUCCEEDED, None, None
        began = time.monotonic()
        try:
            work(progress)
        except Cancelled:
            state = RunState.CANCELLED
        except Exception as problem:
            state = RunState.FAILED
            error = getattr(problem, "detail", None)
            next_step = getattr(problem, "next_step", None)
            if error is None:
                log.exception("The run %s failed", run_id)
                error = "Something unexpected went wrong."
                next_step = "Start it again. If it fails again, look at the log."
        try:
            with db.session() as session:
                row = session.get_one(RunRow, run_id)
                row.state, row.error, row.error_next_step = state, error, next_step
                row.done, row.total, row.result = (
                    progress.done,
                    progress.total,
                    dict(progress.counts),
                )
                row.finished_at = utc_now()
        except Exception:
            log.exception("The end of the run %s could not be saved", run_id)
        finally:
            self._live.pop(run_id, None)
            self._threads.pop(run_id, None)
        log.info("Run %s: %s after %.1f s", run_id, state, time.monotonic() - began)

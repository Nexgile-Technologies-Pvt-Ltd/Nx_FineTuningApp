"""Slow work in a thread of the engine, which a job of the core follows.

A sync and the reading of documents need the database, the network guard and the secrets at
every step, and a job runs in a process that has none of them (``docs/decisions/E01.6.md``).
So the job starts the work here, asks how far it is, and tells it to stop. The heavy part, the
document reader, runs in a program of its own anyway.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from nx_engine.modules.sources.sync import Progress

log = logging.getLogger(__name__)
#: How long the engine waits for its threads when a workspace closes.
CLOSE_SECONDS = 5.0

type Report = Callable[[Progress], None]
type ShouldStop = Callable[[], bool]
type Task = Callable[[Mapping[str, Any], Report, ShouldStop], Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class HowFar:
    done: int
    total: int | None
    is_over: bool


class _Running:
    def __init__(self, task: Task, payload: Mapping[str, Any], lane: str) -> None:
        self.lane = lane
        self.progress = Progress(0, None)
        self.over = threading.Event()
        self._stop = threading.Event()
        """Set when somebody ended the work early, so its result is not the end of the job."""
        self._result: Mapping[str, Any] = {}
        self._error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run, args=(task, payload), name="sources", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        if not self.over.is_set():
            self._stop.set()

    @property
    def was_stopped(self) -> bool:
        return self._stop.is_set()

    def result(self) -> Mapping[str, Any]:
        if self._error is not None:
            raise self._error
        return self._result

    def _run(self, task: Task, payload: Mapping[str, Any]) -> None:
        try:
            self._result = task(payload, self._report, self._stop.is_set)
        except BaseException as error:
            self._error = error
        finally:
            self.over.set()

    def _report(self, progress: Progress) -> None:
        self.progress = progress


class Works:
    """The work of one open workspace. Work in the same lane never runs at the same time."""

    def __init__(self) -> None:
        self._running: dict[str, _Running] = {}
        self._lock = threading.Lock()

    def begin(self, name: str, lane: str, task: Task, payload: Mapping[str, Any]) -> bool:
        """Starts the work, or finds it. ``False`` when the lane is still busy."""
        with self._lock:
            self._running = {
                key: work
                for key, work in self._running.items()
                if not (work.over.is_set() and work.was_stopped)
            }
            there = self._running.get(name)
            if there is not None and not there.was_stopped:
                return True
            if self.is_busy(lane):
                return False
            work = self._running[name] = _Running(task, payload, lane)
        work.start()
        return True

    def is_busy(self, lane: str) -> bool:
        return any(w.lane == lane and not w.over.is_set() for w in self._running.values())

    def how_far(self, name: str) -> HowFar:
        work = self._running[name]
        # Look at the end first, so that the last numbers are never missed.
        is_over = work.over.is_set()
        return HowFar(work.progress.done, work.progress.total, is_over)

    def stop(self, name: str) -> None:
        work = self._running.get(name)
        if work is not None:
            work.stop()

    def take_result(self, name: str) -> Mapping[str, Any]:
        """Returns the result once, or raises the error that ended the work."""
        with self._lock:
            work = self._running.pop(name)
        return work.result()

    def close(self) -> None:
        with self._lock:
            running = list(self._running.values())
            self._running.clear()
        for work in running:
            work.stop()
        for work in running:
            if not work.over.wait(CLOSE_SECONDS):
                log.warning("Some work of sources did not stop in time")

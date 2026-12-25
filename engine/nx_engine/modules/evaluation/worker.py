"""Does the runs one after the other, in a thread of the engine.

`core.jobs` (#28) will take this over. Until then this class is the only place that knows
about the thread, and everything it needs to go on is in the database.
"""

from __future__ import annotations

import logging
import queue
import threading
import traceback
from collections.abc import Callable, Iterable

_log = logging.getLogger(__name__)


class Worker:
    def __init__(self, work: Callable[[str], None]) -> None:
        self._work = work
        self._queue: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None

    def start(self, waiting: Iterable[str] = ()) -> None:
        """`waiting` are the runs that were not finished when the app closed."""
        if self._thread is not None:
            return
        for run_id in waiting:
            self._queue.put(run_id)
        self._thread = threading.Thread(target=self._loop, name="nx-evaluation", daemon=True)
        self._thread.start()

    def submit(self, run_id: str) -> None:
        self._queue.put(run_id)

    def stop(self, seconds: float = 10.0) -> None:
        """Ends after the current run has stopped. Cancel that one first."""
        if self._thread is None:
            return
        self._queue.put(None)
        self._thread.join(seconds)
        self._thread = None

    def _loop(self) -> None:
        while (run_id := self._queue.get()) is not None:
            try:
                self._work(run_id)
            except Exception as problem:
                # The message could hold the text of a case, so only the place is logged.
                where = "".join(traceback.format_tb(problem.__traceback__))
                _log.error("Run %s stopped with %s:\n%s", run_id, type(problem).__name__, where)

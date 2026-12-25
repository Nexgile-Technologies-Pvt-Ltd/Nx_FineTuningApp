"""Does pieces of work one after the other, in a thread of the engine.

A piece is only an ID, and everything that is needed to go on with it is in the database.
"""

from __future__ import annotations

import logging
import queue
import threading
import traceback
from collections.abc import Callable, Iterable

_log = logging.getLogger(__name__)


class Worker:
    def __init__(self, name: str, work: Callable[[str], None]) -> None:
        self._name = name
        self._work = work
        self._queue: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None

    def start(self, waiting: Iterable[str] = ()) -> None:
        """`waiting` is the work that was not finished when the app closed."""
        if self._thread is not None:
            return
        for item in waiting:
            self._queue.put(item)
        self._thread = threading.Thread(target=self._loop, name=self._name, daemon=True)
        self._thread.start()

    def submit(self, item: str) -> None:
        self._queue.put(item)

    def stop(self, seconds: float = 10.0) -> None:
        """Ends after the current piece has stopped. Cancel that one first."""
        if self._thread is None:
            return
        self._queue.put(None)
        self._thread.join(seconds)
        self._thread = None

    def _loop(self) -> None:
        while (item := self._queue.get()) is not None:
            try:
                self._work(item)
            except Exception as problem:
                # The message could hold the text of a case, so only the place is logged.
                where = "".join(traceback.format_tb(problem.__traceback__))
                _log.error(
                    "%s %s stopped with %s:\n%s", self._name, item, type(problem).__name__, where
                )

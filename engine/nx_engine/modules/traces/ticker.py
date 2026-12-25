"""Does the regular work of this module, in a thread of its own."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence

log = logging.getLogger(__name__)

TICK_SECONDS = 60.0
CLOSE_SECONDS = 10.0


class Ticker:
    """Calls each task at once, and then again and again."""

    def __init__(self, tasks: Sequence[Callable[[], object]], seconds: float = TICK_SECONDS):
        self._tasks = tasks
        self._seconds = seconds
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="traces regular work", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        if self._thread.is_alive():
            self._thread.join(CLOSE_SECONDS)

    def _run(self) -> None:
        while not self._closed.is_set():
            for task in self._tasks:
                try:
                    task()
                except Exception as error:
                    # It goes on, because a clean-up that ends would go unnoticed. The log gets
                    # no words of the error, which could quote a text.
                    log.error("Regular work of traces failed: %s", type(error).__name__)
            self._closed.wait(self._seconds)

"""Does something again and again, in a thread of its own."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

EVERY_SECONDS = 15 * 60.0
FIRST_AFTER_SECONDS = 60.0
"""Not in the first minute, when the app has better things to do (proposed)."""


class Clock:
    def __init__(
        self,
        look: Callable[[], object],
        *,
        name: str,
        first: float = FIRST_AFTER_SECONDS,
        every: float = EVERY_SECONDS,
    ) -> None:
        self._look = look
        self._first = first
        self._every = every
        self._closed = False
        self._now = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        """Do not wait for the next time."""
        self._now.set()

    def close(self) -> None:
        self._closed = True
        self._now.set()
        if self._thread.is_alive():
            self._thread.join(5.0)

    def _run(self) -> None:
        self._now.wait(self._first)
        while not self._closed:
            self._now.clear()
            try:
                self._look()
            except Exception:
                log.exception("The work of the thread %s failed", self._thread.name)
            self._now.wait(self._every)

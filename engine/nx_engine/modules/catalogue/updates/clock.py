"""Looks for a newer list again and again, in a thread of its own."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

EVERY_SECONDS = 15 * 60.0
FIRST_AFTER_SECONDS = 60.0
"""Not in the first minute, when the app has better things to do (proposed)."""


class Clock:
    def __init__(self, look: Callable[[], object], *, first: float = FIRST_AFTER_SECONDS) -> None:
        self._look = look
        self._first = first
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="catalogue-lists", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        if self._thread.is_alive():
            self._thread.join(5.0)

    def _run(self) -> None:
        wait = self._first
        while not self._closed.wait(wait):
            wait = EVERY_SECONDS
            try:
                self._look()
            except Exception:
                log.exception("The app could not look for a newer list of models")

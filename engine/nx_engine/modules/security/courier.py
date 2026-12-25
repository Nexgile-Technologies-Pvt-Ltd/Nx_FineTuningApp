"""A thread that works when there is something to do, and otherwise sleeps."""

from __future__ import annotations

import contextvars
import logging
import threading
from collections.abc import Callable
from typing import Final

_log = logging.getLogger(__name__)

EVERY: Final = 5.0
"""Seconds between two rounds while there is work (proposed)."""
GOODBYE: Final = 2.0
"""Seconds that the end of the engine waits for a round. What was not confirmed goes out again later."""


class Courier:
    def __init__(
        self, name: str, work: Callable[[], bool | float], *, every: float = EVERY
    ) -> None:
        """`work` returns whether it has to look again by itself, or in how many seconds. Otherwise it waits
        for `wake`."""
        self._work = work
        self._every = every
        self._news = threading.Event()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        self._news.set()

    def stop(self) -> None:
        self._stopped.set()
        self._news.set()
        self._thread.join(GOODBYE)

    def _run(self) -> None:
        more: bool | float = True
        said: str | None = None
        while not self._stopped.is_set():
            try:
                # An empty context: the app itself does this, and not whoever woke it.
                more, said = contextvars.Context().run(self._work), None
            except Exception as error:
                if self._stopped.is_set():
                    return
                more, kind = True, type(error).__name__
                if kind != said:  # a full disk, for example, would say the same every few seconds
                    _log.exception("%s could not do its work.", self._thread.name)
                said = kind
            every = self._every if more is True else more or None
            self._news.wait(every)
            self._news.clear()

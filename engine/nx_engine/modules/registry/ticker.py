"""Something that the registry looks at again and again."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

_log = logging.getLogger(__name__)


class Ticker:
    """Calls ``tick`` at once, and then again and again, in a thread of its own."""

    def __init__(self, tick: Callable[[], object], seconds: float, *, name: str) -> None:
        self._tick = tick
        self._seconds = seconds
        self._name = name
        self._closed = False
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"registry {name}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        """Do not wait for the next turn."""
        self._wake.set()

    def close(self) -> None:
        self._closed = True
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(5.0)

    def _run(self) -> None:
        while not self._closed:
            try:
                self._tick()
            except Exception:  # one bad moment must not end it for weeks
                _log.exception("The registry could not look at its %s", self._name)
            self._wake.wait(self._seconds)
            self._wake.clear()

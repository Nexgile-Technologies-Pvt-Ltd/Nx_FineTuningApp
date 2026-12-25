"""Does something at the start, and then again and again, in a thread of its own."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

#: Seconds. A change of a price wakes it at once. The rest of the hour is for prices that begin on a
#: later day, for new token use and for the catalogue.
LOOK_EVERY = 3600.0


class Ticker:
    def __init__(self, tick: Callable[[], object], seconds: float) -> None:
        self._tick = tick
        self._seconds = seconds
        self._closed = False
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="fit-watch", daemon=True)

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
            except Exception:
                log.exception("The answers of the fit check could not be compared with today")
            self._wake.wait(self._seconds)
            self._wake.clear()

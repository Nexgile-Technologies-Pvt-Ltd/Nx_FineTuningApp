"""How long a model server worked, and for whom."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Worked:
    """Seconds. What is left of a period is the time in which the server only waited."""

    for_users: float
    for_tests: float
    """In these, the app itself asked at least one question. `llm` writes this time into the
    ledger, so nobody else may count it."""


class Work:
    """A second belongs to a test as soon as one test question is open, however many questions of
    real users are open beside it. So no second counts twice."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._open = {True: 0, False: 0}
        self._seconds = {True: 0.0, False: 0.0}
        self._since = clock()

    def begin(self, is_live: bool) -> None:
        self._change(is_live, 1)

    def end(self, is_live: bool) -> None:
        self._change(is_live, -1)

    def take(self) -> Worked:
        """Since the last time that somebody took it."""
        with self._lock:
            self._share()
            worked = Worked(self._seconds[True], self._seconds[False])
            self._seconds = {True: 0.0, False: 0.0}
            return worked

    def _change(self, is_live: bool, by: int) -> None:
        with self._lock:
            self._share()
            self._open[is_live] += by

    def _share(self) -> None:
        now = self._clock()
        if self._open[False]:
            self._seconds[False] += now - self._since
        elif self._open[True]:
            self._seconds[True] += now - self._since
        self._since = now

"""How much time the gateway itself adds (NFR-6).

The clock of one request runs from the arrival of its headers to the last byte of
the answer. Three parts of it are not ours: waiting for the caller, connecting to
the model, and waiting for the model. What is left is the time that the gateway added.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from time import perf_counter
from typing import Any

#: The figures on the screen come from this many of the latest answers.
KEPT = 10_000


class Stopwatch:
    def __init__(self) -> None:
        self.started = perf_counter()
        self.not_ours = 0.0
        self._sent: float | None = None
        self._connecting: float | None = None

    @contextmanager
    def waiting(self) -> Iterator[None]:
        """Time that passes in here belongs to the caller or to the model."""
        begin = perf_counter()
        try:
            yield
        finally:
            self.not_ours += perf_counter() - begin

    async def trace(self, name: str, info: Any) -> None:
        """Called by the HTTP client at each step of sending a request."""
        now = perf_counter()
        _, _, step = name.partition(".")
        if step in ("connect_tcp.started", "start_tls.started"):
            self._connecting = now
        elif step.startswith(("connect_tcp.", "start_tls.")):
            if self._connecting is not None:
                self.not_ours += now - self._connecting
                self._connecting = None
        elif step == "send_request_body.complete":
            self._sent = now
        elif (
            step.startswith("receive_response_headers.")
            and not step.endswith(".started")
            and self._sent is not None
        ):
            self.not_ours += now - self._sent
            self._sent = None

    def elapsed_ms(self) -> float:
        return (perf_counter() - self.started) * 1000

    def added_ms(self) -> float:
        return max(0.0, self.elapsed_ms() - self.not_ours * 1000)


class AddedTimes:
    def __init__(self) -> None:
        self._values: deque[float] = deque(maxlen=KEPT)

    def add(self, milliseconds: float) -> None:
        self._values.append(milliseconds)

    def summary(self) -> dict[str, float | int | None]:
        values = sorted(self._values)
        return {
            "added_ms_p50": percentile(values, 50),
            "added_ms_p95": percentile(values, 95),
            "measured_requests": len(values),
        }


def percentile(sorted_values: Sequence[float], percent: int) -> float | None:
    """The nearest rank: always a value that was measured, never one in between."""
    if not sorted_values:
        return None
    return sorted_values[max(0, math.ceil(len(sorted_values) * percent / 100) - 1)]

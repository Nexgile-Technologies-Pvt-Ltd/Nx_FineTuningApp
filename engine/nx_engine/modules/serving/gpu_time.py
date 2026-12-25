"""Writes into the ledger how long model servers held a GPU, and how long they only waited.

An idle GPU costs as much as a busy one, so its time must not be missing (FIN-3). The ledger
splits it between the lines. What the app itself asks is written by `llm`. Here only the
rest counts, see `work.py`.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from nx_engine.contracts.compute import Gpu
from nx_engine.contracts.cost import (
    MAX_GPU_TIME,
    THIS_COMPUTER,
    CostSource,
    GpuLineUse,
    GpuTime,
    SourceKind,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.serving.work import Work

log = logging.getLogger(__name__)

EVERY = 15 * 60.0
"""After a crash of the app, at most so much is missing (proposed)."""
MOST_LATE = 1000
"""Pieces that wait for a ledger that takes nothing."""


@dataclass(slots=True, eq=False)
class Held:
    """A server on a GPU."""

    id: str
    gpu: Gpu
    work: Work
    since: datetime
    """Of what is not in the ledger yet. Loading counts too, because it takes the memory."""
    began: float
    pieces: int = 0


class Meter:
    def __init__(
        self,
        write: Callable[[GpuTime], object],
        name_of: Callable[[Gpu], str],
        clock: Callable[[], datetime],
        *,
        every: float = EVERY,
        seconds: Callable[[], float] = time.monotonic,
    ) -> None:
        """`name_of` gives the name in the price book."""
        self._write = write
        self._name_of = name_of
        self._clock = clock
        self.every = every
        self._seconds = seconds
        self._lock = threading.Lock()
        self._tokens: Counter[str] = Counter()
        self._late: list[GpuTime] = []

    def used(self, endpoint_id: str, tokens: int) -> None:
        """The gateway has reported a request."""
        with self._lock:
            self._tokens[endpoint_id] += tokens

    def begin(self, gpu: Gpu, work: Work, since: datetime, began: float) -> Held:
        return Held(new_id(), gpu, work, since, began)

    def count(
        self, servers: Sequence[Held], lines: Mapping[str, Sequence[str]], source: str
    ) -> None:
        """Everything until now. `lines` names the endpoints of each line, and `source` is the
        endpoint that an entry in the ledger leads to."""
        with self._lock:
            tokens = {
                line_id: sum(self._tokens.pop(endpoint_id, 0) for endpoint_id in endpoints)
                for line_id, endpoints in lines.items()
            }
        uses = tuple(GpuLineUse(line_id, count) for line_id, count in sorted(tokens.items()))
        found: list[GpuTime] = []
        for held in servers:
            found += self._pieces(held, uses, CostSource(SourceKind.JOB, source))
        with self._lock:
            found, self._late = [*self._late, *found], []
        for number, time_ in enumerate(found):
            try:
                self._write(time_)
            except Exception:
                log.exception("The time of a GPU is not in the ledger yet. Trying again later.")
                with self._lock:
                    self._late = [*found[number:], *self._late][-MOST_LATE:]
                return

    def _pieces(
        self, held: Held, uses: tuple[GpuLineUse, ...], source: CostSource
    ) -> list[GpuTime]:
        now, moment = self._seconds(), self._clock()
        worked = held.work.take()
        whole = round(now - held.began - worked.for_tests)
        busy = min(whole, round(worked.for_users))
        started, held.since, held.began = held.since, moment, now
        found = []
        while whole > 0:  # After a computer has slept, there can be more than one.
            seconds = min(whole, MAX_GPU_TIME)
            held.pieces += 1
            found.append(
                GpuTime(
                    key=f"server:{held.id}:{held.pieces}",
                    started_at=started,
                    seconds=seconds,
                    busy_seconds=min(busy, seconds),
                    gpu=self._name_of(held.gpu),
                    path=THIS_COMPUTER,
                    lines=uses,
                    source=source,
                )
            )
            whole, busy = whole - seconds, max(0, busy - seconds)
            started += timedelta(seconds=seconds)
        return found

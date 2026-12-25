"""The time in which a GPU of the user's own answers questions, for the ledger.

A provider sells tokens. A GPU of one's own, or one that is rented by the hour, costs time. So
its calls get an entry with GPU time beside the one with their tokens (DST-8).

- Calls at the same time share the GPU. Each second counts once, and those who ask at that moment
  share it equally.
- Only the time in which it answers counts. Nobody here knows how long a rented server waited.
- The time of a job is written down in whole seconds, and the rest goes to its next entry.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

from nx_engine.contracts.compute import Compute, ComputeError, price_name
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.pricing import GpuUsage, Pricing
from nx_engine.core.errors import AppError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

log = logging.getLogger(__name__)

WRITE_EVERY_SECONDS = 60.0
"""While a job asks without a break, its time reaches the ledger this often, so that a budget by
the hour is kept."""

MOST_RESTS = 200


@dataclass(frozen=True, slots=True)
class Gpus:
    """The GPUs that answer, as the price book knows them."""

    path: str
    name: str
    count: int = 1


@dataclass(frozen=True, slots=True)
class GpuWork:
    """Who has the GPUs work, and what that is written down for."""

    gpus: Gpus
    scope: CostScope
    source: CostSource


@dataclass(slots=True)
class _Owed:
    seconds: float
    began: datetime


@dataclass(slots=True)
class _State:
    since: float
    open: dict[GpuWork, int] = field(default_factory=dict)
    """How many calls each of them has open."""

    owed: dict[GpuWork, _Owed] = field(default_factory=dict)
    """Time that is not in the ledger yet."""


class ThisGpu:
    """The name of the GPU of this computer in the price book."""

    ASK_AGAIN_SECONDS = 300.0

    def __init__(self, compute: Callable[[], Compute], pricing: Pricing) -> None:
        self._compute = compute
        self._pricing = pricing
        self._name: str | None = None
        self._until = -math.inf

    def name(self) -> str | None:
        """None when a processor does the work, or when nobody knows."""
        if time.monotonic() >= self._until:
            self._name = self._look()
            self._until = time.monotonic() + self.ASK_AGAIN_SECONDS
        return self._name

    def _look(self) -> str | None:
        try:
            gpu = self._compute().probe().chosen_gpu
        except (ComputeError, AppError) as error:
            log.warning("the GPU time of model calls is not counted: %s", error)
            return None
        if gpu is None or not gpu.can_serve:
            return None
        # The price book may have it under its full name, or under a short one.
        full = self._pricing.gpu_price(gpu.name, THIS_COMPUTER, utc_now())
        return gpu.name if full.price is not None else price_name(gpu)


class GpuClock:
    def __init__(
        self,
        write: Callable[[CostEntry], object],
        now: Callable[[], datetime] = utc_now,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._write = write
        self._now = now
        self._clock = clock
        self._lock = threading.Lock()
        self._states: dict[Gpus, _State] = {}

    @contextmanager
    def working(self, work: GpuWork | None) -> Iterator[None]:
        """Around each call. None means that nobody pays for a GPU here."""
        if work is None:
            yield
            return
        with self._lock:
            state = self._states.setdefault(work.gpus, _State(since=self._clock()))
            self._share(state)
            state.open[work] = state.open.get(work, 0) + 1
            state.owed.setdefault(work, _Owed(0.0, self._now()))
        try:
            yield
        finally:
            with self._lock:
                self._share(state)
                state.open[work] -= 1
                if not state.open[work]:
                    del state.open[work]
                entry = self._due(state, work)
            if entry is not None:
                self._write(entry)

    def _share(self, state: _State) -> None:
        """Give the time since the last look to those who asked in it."""
        now = self._clock()
        for work in state.open:
            state.owed[work].seconds += (now - state.since) / len(state.open)
        state.since = now

    def _due(self, state: _State, work: GpuWork) -> CostEntry | None:
        owed, still_open = state.owed[work], work in state.open
        if still_open and owed.seconds < WRITE_EVERY_SECONDS:
            return None
        if not still_open and work.source.kind is SourceKind.REQUEST:
            seconds = max(1, round(owed.seconds))  # nothing comes after it
        else:
            seconds = int(owed.seconds)
        began = owed.began
        owed.seconds -= seconds
        owed.began = self._now()
        if not still_open:
            self._forget_old_rests(state, work, owed)
        if seconds < 1:
            return None
        return CostEntry(
            key=f"llm-gpu:{new_id()}",
            occurred_at=began,
            scope=work.scope,
            source=work.source,
            item=work.gpus.name,
            path=work.gpus.path,
            usage=GpuUsage(work.gpus.count, seconds),
        )

    @staticmethod
    def _forget_old_rests(state: _State, work: GpuWork, owed: _Owed) -> None:
        """Less than a second is left of each job that has ended."""
        del state.owed[work]
        if owed.seconds > 0 and work.source.kind is not SourceKind.REQUEST:
            state.owed[work] = owed  # at the end, as the newest
        for old in [one for one in state.owed if one not in state.open][:-MOST_RESTS]:
            del state.owed[old]

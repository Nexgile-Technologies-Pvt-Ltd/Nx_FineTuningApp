"""Shares one model server between its adapters.

llama.cpp cannot calculate two adapters in one batch. It then always works for the first
busy slot, so an adapter with steady traffic keeps the others waiting without an end
(measured, see docs/decisions/E15.6.md). Here each adapter gets its turn: when others are
waiting, it may start as many requests as there are slots, and then the next one is on.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Hashable
from contextlib import asynccontextmanager


class Turns:
    """Belongs to one event loop. With `mixes`, the server can calculate several adapters
    together, as vLLM does. The adapters then only take turns with who starts next."""

    def __init__(self, slots: int, *, mixes: bool = False) -> None:
        self._slots = slots
        self._mixes = mixes
        self._waiting: OrderedDict[Hashable, deque[asyncio.Future[None]]] = OrderedDict()
        self._on: Hashable = None
        self._running = 0
        self._left = slots

    @property
    def running(self) -> int:
        return self._running

    @property
    def waiting(self) -> int:
        return sum(len(queue) for queue in self._waiting.values())

    @asynccontextmanager
    async def turn(self, who: Hashable) -> AsyncIterator[None]:
        """Wait until a request for this adapter may start."""
        place: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiting.setdefault(who, deque()).append(place)
        self._go_on()
        try:
            await place
        except asyncio.CancelledError:
            if place.done() and not place.cancelled():
                self._running -= 1  # It was let in at the same moment.
            else:
                self._forget(who, place)
            self._go_on()
            raise
        try:
            yield
        finally:
            self._running -= 1
            self._go_on()

    def _forget(self, who: Hashable, place: asyncio.Future[None]) -> None:
        queue = self._waiting.get(who)
        if queue and place in queue:
            queue.remove(place)
        if not queue:
            self._waiting.pop(who, None)

    def _go_on(self) -> None:
        while self._waiting and self._running < self._slots:
            others = any(who != self._on for who in self._waiting)
            mine = self._waiting.get(self._on)
            if mine is None or (others and (self._mixes or self._left <= 0)):
                if self._running and not self._mixes:
                    return  # The next adapter starts when this one has finished.
                if mine is not None:
                    self._waiting.move_to_end(self._on)
                self._on, mine = next(iter(self._waiting.items()))
                self._left = self._slots
            place = mine.popleft()
            if not mine:
                del self._waiting[self._on]
            if not place.cancelled():
                self._left -= 1
                self._running += 1
                place.set_result(None)

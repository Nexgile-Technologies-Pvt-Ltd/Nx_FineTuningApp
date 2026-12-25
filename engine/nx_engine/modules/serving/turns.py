"""One queue for the servers of a model, shared between its adapters.

A model can run on several GPUs. A question then goes to the server with the most room, and one
that waits takes the first place that gets free, on whichever server that is.

llama.cpp cannot calculate two adapters in one batch. It then always works for the first
busy slot, so an adapter with steady traffic keeps the others waiting without an end
(measured, see docs/decisions/E15.6.md). Here each adapter gets its turn: when others are
waiting, it may start as many requests as there are slots, and then the next one is on.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Hashable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from nx_engine.modules.serving.work import Work

KEPT_TIMES = 5000
"""Times of answers that are kept for `signals`. More than one minute ever needs (proposed)."""


class GoneError(Exception):
    """No server is there now. Whoever waited asks for a turn again when there is one."""


class TooLongError(Exception):
    """It has waited for as long as it may."""


class Place:
    """One server, as far as the turns have to know it."""

    def __init__(self, slots: int, *, mixes: bool = False) -> None:
        """With `mixes`, the server can calculate several adapters together, as vLLM does. The
        adapters then only take turns with who starts next."""
        self.slots = slots
        self.mixes = mixes
        self.adapters: frozenset[str] | None = None
        """Those that it has loaded. None when nobody has said."""
        self.running = 0
        self.work = Work()
        self.on: Hashable = None
        self.left = slots

    def serves(self, who: Hashable) -> bool:
        return who is None or self.adapters is None or who in self.adapters


@dataclass(slots=True, eq=False)
class _Ticket[P: Place]:
    turn: asyncio.Future[P]
    since: float
    is_live: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Signals:
    """How well the servers keep up with the questions of real users."""

    waiting: int
    """Questions that wait for a turn now."""
    running: int
    """Every kind of question."""
    slots: int
    """So many can run at once."""
    first_words: Sequence[float] = field(default=())
    """How long each question of the last minute waited for its first word, in seconds. One that
    still waits counts with its time until now, so a queue shows before anybody has an answer."""


class Turns[P: Place]:
    """Requests come from one event loop. The servers can be changed from any thread, and then
    `go_on` has to run on that loop."""

    def __init__(self, *places: P, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        """Held for a moment only. Nothing below is read or changed without it."""
        self._places: tuple[P, ...] = places
        self._waiting: OrderedDict[Hashable, deque[_Ticket[P]]] = OrderedDict()
        self._times: deque[tuple[float, float]] = deque(maxlen=KEPT_TIMES)

    @property
    def places(self) -> tuple[P, ...]:
        return self._places

    @property
    def running(self) -> int:
        with self._lock:
            return sum(place.running for place in self._places)

    @property
    def waiting(self) -> int:
        with self._lock:
            return sum(len(queue) for queue in self._waiting.values())

    def change(self, places: Sequence[P]) -> None:
        """From now on, no new request goes to a server that is not in here."""
        with self._lock:
            self._places = tuple(places)

    def any(self, who: Hashable) -> P | None:
        """A server for a request that needs no turn, because the model calculates nothing."""
        return next((place for place in self._places if place.serves(who)), None)

    @asynccontextmanager
    async def turn(
        self, who: Hashable, *, is_live: bool = False, most_wait: float | None = None
    ) -> AsyncIterator[P]:
        """Wait until a request for this adapter may start, and on which server. Raises GoneError,
        and TooLongError after `most_wait` seconds."""
        ticket = _Ticket(asyncio.get_running_loop().create_future(), self._clock(), is_live)
        with self._lock:
            self._waiting.setdefault(who, deque()).append(ticket)
        self.go_on()
        try:
            await asyncio.wait((ticket.turn,), timeout=most_wait)
            if not ticket.turn.done():
                raise TooLongError
            place = ticket.turn.result()
        except (asyncio.CancelledError, TooLongError):
            let_in = ticket.turn.done() and ticket.turn.exception() is None
            if let_in:
                self._leave(ticket.turn.result(), is_live)  # It was let in at the same moment.
            else:
                self._forget(who, ticket)
            raise
        try:
            yield place
        finally:
            self._leave(place, is_live)

    def go_on(self) -> None:
        """Let in whoever can start now. Only on the loop of the requests."""
        with self._lock:
            if not self._places:
                for queue in self._waiting.values():
                    for ticket in queue:
                        if not ticket.turn.done():
                            ticket.turn.set_exception(GoneError())
                self._waiting.clear()
            while self._waiting and self._one_more():
                pass

    # --- the figures ---

    def answered(self, first_word: float) -> None:
        """A question of a real user got its first word after so many seconds."""
        with self._lock:
            self._times.append((self._clock(), first_word))

    def signals(self, seconds: float) -> Signals:
        """Of the last so many seconds."""
        now = self._clock()
        with self._lock:
            waits = [now - t.since for queue in self._waiting.values() for t in queue if t.is_live]
            return Signals(
                waiting=len(waits),
                running=sum(place.running for place in self._places),
                slots=sum(place.slots for place in self._places),
                first_words=(*(took for at, took in self._times if now - at <= seconds), *waits),
            )

    # --- with the lock ---

    def _one_more(self) -> bool:
        """The server with the most room comes first."""
        for place in sorted(self._places, key=lambda place: place.running / place.slots):
            if (ticket := self._next_for(place)) is None:
                continue
            place.left -= 1
            place.running += 1
            place.work.begin(ticket.is_live)
            ticket.turn.set_result(place)
            return True
        return False

    def _next_for(self, place: P) -> _Ticket[P] | None:
        if place.running >= place.slots:
            return None
        fitting = [who for who in self._waiting if place.serves(who)]
        if not fitting:
            return None
        is_on = place.on in fitting
        others = any(who != place.on for who in fitting)
        if not is_on or (others and (place.mixes or place.left <= 0)):
            if place.running and not place.mixes:
                return None  # The next adapter starts when this one has finished.
            if is_on:
                self._waiting.move_to_end(place.on)
            place.on = next(who for who in self._waiting if place.serves(who))
            place.left = place.slots
        queue = self._waiting[place.on]
        ticket = queue.popleft()
        if not queue:
            del self._waiting[place.on]
        return ticket

    def _leave(self, place: P, is_live: bool) -> None:
        with self._lock:
            place.running -= 1
            place.work.end(is_live)
        self.go_on()

    def _forget(self, who: Hashable, ticket: _Ticket[P]) -> None:
        with self._lock:
            queue = self._waiting.get(who)
            if queue and ticket in queue:
                queue.remove(ticket)
                if not queue:
                    del self._waiting[who]
        self.go_on()

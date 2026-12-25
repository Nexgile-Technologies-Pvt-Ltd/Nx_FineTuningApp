"""Questions to a copy at another place, for the door.

The door works in one thread for everybody, and the libraries for the other places wait in their
own way. So each question has a thread of its own, and its answer comes back piece by piece.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, asynccontextmanager
from typing import Any

import httpx

from nx_engine.contracts.serving import ServingError
from nx_engine.core.errors import AppError
from nx_engine.modules.serving.door import BUSY_SECONDS, Refusal, Upstream
from nx_engine.modules.serving.outside.base import (
    Answer,
    PlaceUnreachableError,
    Question,
)

log = logging.getLogger(__name__)

MOST_WAITING = 256
"""Pieces that wait for a slow caller. The thread then waits too."""

type Ask = Callable[[Question], AbstractContextManager[Answer]]


class Outside(Upstream):
    """A copy at another place, as the door sees it."""

    def __init__(self, ask: Ask, slots: int) -> None:
        super().__init__("", "", slots, lambda body, adapter: body, mixes=True)
        self._ask = ask
        self._threads = ThreadPoolExecutor(slots, "serving-outside")

    def close(self) -> None:
        self._threads.shutdown(wait=False, cancel_futures=True)

    @asynccontextmanager
    async def answer(
        self, client: httpx.AsyncClient, operation: str, body: Mapping[str, Any]
    ) -> AsyncGenerator[httpx.Response]:
        question = Question(operation=operation, body=body, in_pieces=bool(body.get("stream")))
        bridge = _Bridge(asyncio.get_running_loop())
        try:
            self._threads.submit(bridge.work, self._ask, question)
        except RuntimeError:
            raise Refusal(503, "stopped", "This copy is not used any more.") from None
        try:
            status, kind = await bridge.begun
            yield httpx.Response(
                status, headers={"content-type": kind}, stream=_Stream(bridge.pieces())
            )
        finally:
            bridge.leave()


class _Stream(httpx.AsyncByteStream):
    def __init__(self, pieces: AsyncIterator[bytes]) -> None:
        self._pieces = pieces

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._pieces


class _Bridge:
    """From the thread of a question to the loop of the door."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.begun: asyncio.Future[tuple[int, str]] = loop.create_future()
        self._arrived: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
        self._room = threading.Semaphore(MOST_WAITING)
        self._has_left = threading.Event()

    def leave(self) -> None:
        """The caller has hung up, or has everything."""
        self._has_left.set()
        self._room.release()
        if self.begun.done() and not self.begun.cancelled():
            self.begun.exception()  # Somebody has looked at it now.

    async def pieces(self) -> AsyncIterator[bytes]:
        while (piece := await self._arrived.get()) is not None:
            if isinstance(piece, Exception):
                raise piece
            self._room.release()
            yield piece

    def _on_loop(self, work: Callable[[], None]) -> None:
        try:
            self._loop.call_soon_threadsafe(work)
        except RuntimeError:  # The app is closing.
            self._has_left.set()

    def _say(self, status: int, kind: str) -> None:
        if not self.begun.done():
            self.begun.set_result((status, kind))

    def _fail(self, error: Exception) -> None:
        if not self.begun.done():
            self.begun.set_exception(error)
        else:
            self._arrived.put_nowait(httpx.ReadError(type(error).__name__))

    def work(self, ask: Ask, question: Question) -> None:
        """In the thread."""
        if self._has_left.is_set():
            return
        try:
            with ask(question) as answer:
                # The account of the app is no business of the caller, who has the right key.
                status = 502 if answer.status in (401, 403) else answer.status
                kind = answer.kind
                self._on_loop(lambda: self._say(status, kind))
                for piece in answer.pieces():
                    self._room.acquire()
                    if self._has_left.is_set():
                        return
                    self._on_loop(lambda piece=piece: self._arrived.put_nowait(piece))  # type: ignore[misc]
            self._on_loop(lambda: self._arrived.put_nowait(None))
        except Exception as error:
            refusal = refused(error)
            self._on_loop(lambda: self._fail(refusal))


def refused(error: Exception) -> Refusal:
    """For whoever asked the model. The gateway takes the next model of its rule after a 5xx."""
    if isinstance(error, PlaceUnreachableError):
        return Refusal(
            503, "place", f"{error.detail} {error.next_step}", retry_after=str(BUSY_SECONDS)
        )
    if isinstance(error, ServingError | AppError):
        return Refusal(502, "place", f"{error.detail} {error.next_step or ''}".strip())
    log.error("A question to another place failed.", exc_info=error)
    return Refusal(502, "place", "The place of this copy did not answer as it should.")

"""One request that comes twice is asked and paid once.

A gateway in front of ours sends a request again when it waited too long or lost the
connection. By then a model may already work on it. When both carry the same ID, the second one
gets the answer of the first one, also when that is still on its way.

The answers are only in memory, never on the disk, and only for requests that have such an ID.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from typing import Any

type Message = MutableMapping[str, Any]
type Send = Callable[[Message], Awaitable[None]]
type Receive = Callable[[], Awaitable[Message]]

#: An ID that is meant for us. It counts for every agent. The setups of other gateways make one
#: for each request that they receive, not for each time that they ask us.
ID_HEADER = "x-nx-request-id"
#: The usual name. A gateway in front passes it on for an agent that repeats requests by itself,
#: so it goes first. It counts only there: an agent that asks us directly may send it with
#: something else in mind. The clients of OpenAI do not send it by themselves (openai 3.76.1).
USUAL_ID_HEADER = "idempotency-key"
REPEATED_HEADER = (b"x-nx-repeated", b"true")

#: How long a whole answer stays for a second request, and how long a model goes on when the
#: gateway in front has hung up and not come back yet (both proposed).
KEEP_SECONDS = 60.0
WAIT_SECONDS = 5.0
#: For all answers together. The oldest ones go first.
MOST_BYTES = 64 * 1024 * 1024

_LOOK_SECONDS = 0.1


class SharedAnswer:
    """What the first request gets, piece by piece, for others with the same ID."""

    def __init__(self) -> None:
        self.size = 0
        self.readers = 0
        self.done = False
        self.is_whole = False
        self._messages: list[Message] = []
        self._news = asyncio.Event()

    def recording(self, send: Send) -> Send:
        async def record_and_send(message: Message) -> None:
            self._messages.append(message)
            self.size += len(message.get("body", b""))
            if message["type"] == "http.response.start":
                self.is_whole = message["status"] == 200
            self._tell()
            await send(message)

        return record_and_send

    def end(self, *, is_whole: bool) -> None:
        self.done = True
        self.is_whole = self.is_whole and is_whole
        self._tell()

    async def read(self, send: Send, receive: Receive) -> None:
        """Give the answer to a second caller, until it is complete or this one hangs up."""
        passing_on = asyncio.ensure_future(self._pass_on(send))
        gone = asyncio.ensure_future(_hangs_up(receive))
        self.readers += 1
        try:
            await asyncio.wait({passing_on, gone}, return_when=asyncio.FIRST_COMPLETED)
            if passing_on.done():
                await passing_on
        finally:
            self.readers -= 1
            for task in (passing_on, gone):
                task.cancel()
            await asyncio.gather(passing_on, gone, return_exceptions=True)

    async def still_wanted(self, work: asyncio.Future[None]) -> bool:
        """The first caller has hung up. Returns True when ``work`` has ended, and False when
        nobody came back for its answer in time."""
        alone = 0.0
        while not work.done():
            await asyncio.wait({work}, timeout=_LOOK_SECONDS)
            alone = 0.0 if self.readers else alone + _LOOK_SECONDS
            if alone >= WAIT_SECONDS:
                return False
        return True

    async def _pass_on(self, send: Send) -> None:
        number = 0
        while True:
            while number < len(self._messages):
                message = self._messages[number]
                number += 1
                if message["type"] == "http.response.start":
                    message = {**message, "headers": [*message["headers"], REPEATED_HEADER]}
                await send(message)
            if self.done:
                return
            await self._news.wait()

    def _tell(self) -> None:
        news, self._news = self._news, asyncio.Event()
        news.set()


class Repeats:
    def __init__(self) -> None:
        # The oldest first.
        self._answers: OrderedDict[bytes, SharedAnswer] = OrderedDict()

    @staticmethod
    def name_of(
        headers: Mapping[str, str], *same: str, body: bytes, is_gateway: bool
    ) -> bytes | None:
        """None when the request has no ID. ``same`` and the body must be equal, too: nobody
        may get the answer to something else because an ID was used twice."""
        usual = headers.get(USUAL_ID_HEADER) if is_gateway else None
        found = usual or headers.get(ID_HEADER)
        if not found:
            return None
        parts = [part.encode() for part in (found, *same)] + [body]
        whole = hashlib.sha256()
        for part in parts:
            whole.update(hashlib.sha256(part).digest())
        return whole.digest()

    def find(self, name: bytes) -> SharedAnswer | None:
        return self._answers.get(name)

    def begin(self, name: bytes) -> SharedAnswer:
        answer = self._answers[name] = SharedAnswer()
        return answer

    def end(self, name: bytes, *, is_whole: bool) -> None:
        """Only a whole answer is worth keeping. After an error, the next request shall get a
        new chance."""
        answer = self._answers[name]
        answer.end(is_whole=is_whole)
        if not answer.is_whole:
            del self._answers[name]
            return
        asyncio.get_running_loop().call_later(KEEP_SECONDS, self._forget, name, answer)
        size = sum(one.size for one in self._answers.values())
        for old, one in list(self._answers.items()):
            if size <= MOST_BYTES:
                break
            if one.done:
                size -= one.size
                del self._answers[old]

    def _forget(self, name: bytes, answer: SharedAnswer) -> None:
        if self._answers.get(name) is answer:
            del self._answers[name]


async def _hangs_up(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass

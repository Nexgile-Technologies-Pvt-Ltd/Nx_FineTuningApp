"""Sends requests: in parallel up to a limit, again when a service is busy, and until a cancel.

The callers block, and the connections live on one event loop in a thread of its own. That way
a cancel closes a connection at once, also while the service is silent. Closing a socket from
another thread does not do that on every system.
"""

from __future__ import annotations

import asyncio
import json
import random
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

import httpx

from nx_engine.contracts.llm import CancelToken
from nx_engine.contracts.security import Egress, EgressPurpose, EgressRefusedError
from nx_engine.modules.llm.wire import Answer, HttpCall, Service, Trouble, read_pieces

MAX_ERROR_BYTES = 65_536
CONNECT_SECONDS = 20.0


class Cancelled(Exception):
    """The caller cancelled. The connection is closed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Patience:
    """How often and how long to try again. All numbers are proposed."""

    first_seconds: float = 0.5
    longest_seconds: float = 30.0
    busy_tries: int = 8
    """With these numbers the last try comes about a minute and a half after the first."""

    other_tries: int = 4
    most_seconds_asked: float = 300.0
    """When a service asks for a longer wait than this, the caller gets the error instead."""

    def tries(self, trouble: Trouble) -> int:
        return self.busy_tries if trouble.is_busy else self.other_tries

    def wait(self, trouble: Trouble, tried: int) -> float:
        """Seconds before the next try. It doubles each time, with some chance in it, so that
        many calls that failed together do not come back together."""
        if trouble.wait_seconds is not None:
            return trouble.wait_seconds + random.uniform(0, self.first_seconds)
        longest = min(self.longest_seconds, self.first_seconds * 2 ** (tried - 1))
        return random.uniform(longest / 2, longest)


@dataclass(frozen=True, slots=True, kw_only=True)
class Address:
    """Where a service answers, and with which key."""

    id: str
    """Calls with the same ID share one limit."""

    base_url: str
    key: str
    service: Service
    max_parallel: int
    purpose: EgressPurpose

    def url(self, path: str) -> str:
        base = self.base_url.rstrip("/")
        if path.startswith("/../"):  # beside the last part of the address, not below it
            return base.rpartition("/")[0] + path[3:]
        return base + path

    def __repr__(self) -> str:
        return f"Address({self.id}, {self.base_url})"


class _Line:
    """The calls to one service: a limit, and a pause that counts for all of them."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.places = asyncio.Semaphore(limit)
        self.closed_until = 0.0

    async def wait_for_pause(self) -> None:
        while (left := self.closed_until - time.monotonic()) > 0:
            await asyncio.sleep(left)


_loop_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None


def _running_loop() -> asyncio.AbstractEventLoop:
    """The loop for all calls of this process. It starts with the first call."""
    global _loop
    with _loop_lock:
        if _loop is None or _loop.is_closed():
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="nx-llm-calls", daemon=True).start()
        return _loop


class Sender:
    def __init__(self, egress: Egress, patience: Patience | None = None) -> None:
        self._egress = egress
        self._patience = patience or Patience()
        self._lines: dict[str, _Line] = {}
        self._clients: dict[EgressPurpose, httpx.AsyncClient] = {}

    def ask(
        self,
        address: Address,
        call: HttpCall,
        *,
        silent_seconds: float,
        cancel: CancelToken | None,
        tries: list[Answer],
        say: Callable[[str], None] | None = None,
    ) -> Answer:
        """Send a question, and return the complete answer.

        Every try is added to `tries`, so that the caller can record what each one used, also
        after a `Trouble` or a `Cancelled`. With `say`, each new piece of text is handed over at
        once, and there is no new try after the first piece.
        """

        async def once() -> Answer:
            answer = Answer()
            tries.append(answer)
            try:
                async with self._open(address, "POST", call, silent_seconds) as response:
                    answer.accepted = True
                    async for piece in read_pieces(response.aiter_bytes()):
                        text = address.service.read(piece, answer)
                        if text and say is not None:
                            say(text)
            except asyncio.CancelledError:
                answer.accepted = True
                raise
            except Trouble as trouble:
                if trouble.code in ("service_too_slow", "connection_lost"):
                    # The request may have arrived. An HTTP error says that it was turned down.
                    answer.accepted = answer.accepted or trouble.http_status is None
                raise
            if answer.finish is None:
                raise Trouble("connection_lost", may_retry=True)
            return answer

        def may_repeat() -> bool:
            return say is None or not tries[-1].text

        return self._run(self._with_patience(address, once, may_repeat), cancel)

    def fetch(
        self,
        address: Address,
        call: HttpCall,
        *,
        method: str = "POST",
        silent_seconds: float,
        cancel: CancelToken | None = None,
    ) -> Any:
        """Send a request whose answer comes in one piece of JSON."""

        async def once() -> Any:
            async with self._open(address, method, call, silent_seconds) as response:
                body = await response.aread()
            try:
                return json.loads(body)
            except ValueError:
                raise Trouble("answer_not_readable", may_retry=True) from None

        return self._run(self._with_patience(address, once, lambda: True), cancel)

    def close(self) -> None:
        """Close the connections that wait for the next call."""

        async def close_all() -> None:
            clients, self._clients = self._clients, {}
            for client in clients.values():
                await client.aclose()

        self._run(close_all(), None)

    # --- on the loop ----------------------------------------------------------

    async def _with_patience[T](
        self, address: Address, once: Callable[[], Awaitable[T]], may_repeat: Callable[[], bool]
    ) -> T:
        line = self._lines.get(address.id)
        if line is None or line.limit != address.max_parallel:
            line = self._lines[address.id] = _Line(address.max_parallel)
        tried = 0
        while True:
            async with line.places:
                await line.wait_for_pause()
                tried += 1
                try:
                    return await once()
                except Trouble as trouble:
                    wait = self._patience.wait(trouble, tried)
                    if (
                        not trouble.may_retry
                        or tried >= self._patience.tries(trouble)
                        or wait > self._patience.most_seconds_asked
                        or not may_repeat()
                    ):
                        raise
                    if trouble.is_busy:  # every call to this service has to slow down
                        line.closed_until = max(line.closed_until, time.monotonic() + wait)
            await asyncio.sleep(wait)

    def _open(
        self, address: Address, method: str, call: HttpCall, silent_seconds: float
    ) -> _Opened:
        client = self._clients.get(address.purpose)
        if client is None:
            limits = httpx.Limits(max_connections=None, max_keepalive_connections=20)
            client = self._egress.async_client(address.purpose, limits=limits)
            self._clients[address.purpose] = client
        request = client.build_request(
            method,
            address.url(call.path),
            headers={**address.service.headers(address.key), **call.headers},
            json=call.body if method != "GET" else None,
            timeout=httpx.Timeout(silent_seconds, connect=min(CONNECT_SECONDS, silent_seconds)),
        )
        return _Opened(client, request, address.service)

    # --- between the threads --------------------------------------------------

    @staticmethod
    def _run[T](work: Coroutine[Any, Any, T], cancel: CancelToken | None) -> T:
        """Run the work on the loop and wait for its end. After a cancel, wait until the
        connection is closed, so that nothing arrives later."""
        if cancel is not None and cancel.cancelled:
            work.close()
            raise Cancelled
        loop = _running_loop()
        done: Future[T] = Future()

        async def main() -> None:
            task = asyncio.current_task()
            assert task is not None

            def stop() -> None:
                loop.call_soon_threadsafe(task.cancel)

            undo = cancel.on_cancel(stop) if cancel is not None else None
            try:
                result = await work
            except asyncio.CancelledError:
                done.set_exception(Cancelled())
            except BaseException as error:
                done.set_exception(error)
            else:
                done.set_result(result)
            finally:
                if undo is not None:
                    undo()

        asyncio.run_coroutine_threadsafe(main(), loop)
        return done.result()


class _Opened:
    """`async with` around one response. Everything that goes wrong becomes a `Trouble`."""

    def __init__(self, client: httpx.AsyncClient, request: httpx.Request, service: Service) -> None:
        self._client = client
        self._request = request
        self._service = service
        self._response: httpx.Response | None = None

    async def __aenter__(self) -> httpx.Response:
        try:
            self._response = await self._client.send(self._request, stream=True)
            if self._response.status_code >= 300:
                raise self._service.trouble(
                    self._response.status_code,
                    self._response.headers,
                    await _error_body(self._response),
                )
        except BaseException as error:
            await self._close()
            raise _as_trouble(error) from None
        return self._response

    async def __aexit__(self, kind: object, error: BaseException | None, trace: object) -> None:
        await self._close()
        if error is not None and (known := _as_trouble(error)) is not error:
            raise known from None

    async def _close(self) -> None:
        if self._response is not None:
            await self._response.aclose()


async def _error_body(response: httpx.Response) -> Any:
    body = b""
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > MAX_ERROR_BYTES:
            return None
    try:
        found = json.loads(body)
    except ValueError:
        return None
    # Google puts the error of a stream into a list.
    return found[0] if isinstance(found, list) and found else found


def _as_trouble(error: BaseException) -> BaseException:
    match error:
        case EgressRefusedError() | Trouble():
            return error
        case httpx.ConnectError() | httpx.ConnectTimeout() | httpx.PoolTimeout():
            return Trouble("no_connection", may_retry=True)
        case httpx.TimeoutException():
            return Trouble("service_too_slow", may_retry=True)
        case httpx.TransportError() | httpx.StreamError() | httpx.DecodingError():
            return Trouble("connection_lost", may_retry=True)
        case _:
            return error

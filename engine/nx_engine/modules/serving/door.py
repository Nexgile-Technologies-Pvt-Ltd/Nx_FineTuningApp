"""The only way to a model server (SRV-3).

A model server listens on 127.0.0.1 and asks for a key that only this file knows. Callers
get an address of the door, with a key of their own. The door lets questions
through, and requests to count tokens. Everything else is closed, above all the routes that
load or switch adapters.

The door also makes changes invisible. Its address stays the same when a server restarts, is
replaced or gets a copy on another GPU, and requests that arrive in between wait instead of
failing. A model that was stopped because nobody used it starts with the next request.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import socket
import sys
import threading
import time
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Generator,
    Mapping,
    MutableMapping,
    Sequence,
)
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
import uvicorn

from nx_engine.modules.serving.guard.check import StoppedError
from nx_engine.modules.serving.guard.questions import NotTextError, refusal
from nx_engine.modules.serving.turns import GoneError, Place, TooLongError, Turns

log = logging.getLogger(__name__)

type Message = MutableMapping[str, Any]
type Receive = Callable[[], Awaitable[Message]]
type Send = Callable[[Message], Awaitable[None]]

HOST = "127.0.0.1"
MODELS = "v1/models"
COUNT = "tokenize"
OPEN = {
    "v1/chat/completions",  # llm: passes requests on, makes none
    "v1/completions",
    "v1/embeddings",
    COUNT,
}
CONTROLS = ("lora", "lora_request", "id_slot", "slot_id")
"""Fields that choose adapters or the inner places of a server. Only the door sets them."""

MAX_BODY_BYTES = 64 * 1024 * 1024
HOLD_SECONDS = 120.0
"""How long a request waits while its server starts or is replaced (proposed). Agents of
OpenAI's own client give up after 10 minutes."""
BUSY_SECONDS = 30
"""When a caller may ask again after its question waited too long (proposed). It is longer than
the gateway waits for a model, so the gateway takes the next one of its rule at once."""
STARTING_SECONDS = 20
"""The same, for a model that was asleep (proposed)."""
TIMEOUT = httpx.Timeout(None, connect=10.0)
"""An answer may take as long as it needs. The caller can always hang up."""

_PASSED_ON = {"content-type", "cache-control"}


class Prepare(Protocol):
    def __call__(self, body: dict[str, Any], adapter: str | None) -> dict[str, Any]:
        """The request as this kind of server needs it, with the adapter chosen."""
        ...


class Watch(Protocol):
    """The guardrails of one request, see `guard/keeper.py`."""

    async def question(self, body: dict[str, Any]) -> None:
        """Can change `body`. Raises StoppedError."""
        ...

    async def whole(self, data: bytes) -> bytes: ...
    def stream(self, pieces: AsyncIterator[bytes]) -> AsyncGenerator[bytes]: ...
    def end(self) -> None: ...


type FindWatch = Callable[[str, str, str | None], Watch | None]
"""For a line, a version and the ID of a request. None when the line has no guardrails."""


class Upstream(Place):
    """A running model server, as the door sees it."""

    def __init__(
        self, base_url: str, key: str, slots: int, prepare: Prepare, *, mixes: bool = False
    ) -> None:
        super().__init__(slots, mixes=mixes)
        self.base_url = base_url
        self.key = key
        self.prepare = prepare

    @contextlib.asynccontextmanager
    async def answer(
        self, client: httpx.AsyncClient, operation: str, body: Mapping[str, Any]
    ) -> AsyncGenerator[httpx.Response]:
        """Ask it. Raises httpx.HTTPError when it breaks off, and Refusal."""
        async with client.stream(
            "POST",
            f"{self.base_url}/{operation}",
            json=body,
            headers={
                "Authorization": f"Bearer {self.key}",
                "Accept-Encoding": "identity",
                # A connection from before could break just when it is used again.
                "Connection": "close",
            },
            timeout=TIMEOUT,
        ) as reply:
            yield reply


@dataclass(slots=True, eq=False)
class Entrance:
    """The address of one endpoint."""

    id: str
    model_name: str
    key: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    own_key: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    """For the question that the app itself asks before a version goes live. The guardrails do
    not count for it. Nobody outside of this module gets it."""
    turns: Turns[Upstream] | None = None
    """Without it, or without a server in it, requests wait. Its server is starting then."""
    adapter: str | None = None
    live: tuple[str, str] | None = None
    """The line and the version, when it answers real users. Then the guardrails of the line
    count."""
    most_wait: float | None = None
    """So many seconds may a question wait for its turn. Then the gateway asks the next model."""
    is_asleep: bool = False
    """It was stopped because nobody used it. The next request starts it."""
    problem: str | None = None
    """Why it could not start with the last request."""
    closed_because: str | None = None
    last_used: float = field(default_factory=time.monotonic)
    open_requests: int = 0


class Refusal(Exception):
    """An answer in the format of OpenAI's errors, with a next step in the text."""

    def __init__(self, status: int, code: str, message: str, **headers: str) -> None:
        super().__init__(message)
        self.status = status
        self.headers = {k.replace("_", "-"): v for k, v in headers.items()}
        kind = {
            401: "authentication_error",
            403: "permission_error",
            429: "rate_limit_error",
        }.get(status, "api_error" if status >= 500 else "invalid_request_error")
        self.body = json.dumps(
            {"error": {"message": message, "type": kind, "code": f"serving.{code}"}}
        ).encode()


class CallerGoneError(Exception):
    pass


class Door:
    """Runs in a thread of its own, with its own event loop."""

    def __init__(
        self,
        client: Callable[[], httpx.AsyncClient],
        *,
        hold_seconds: float = HOLD_SECONDS,
        watch: FindWatch = lambda *_: None,
    ) -> None:
        self._make_client = client
        self._watch = watch
        self.on_call: Callable[[str], None] = lambda _: None
        """Called when somebody asks an endpoint that is asleep. It must return at once."""
        self._hold_seconds = hold_seconds
        self._entrances: dict[str, Entrance] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: httpx.AsyncClient | None = None
        self._changed: asyncio.Event | None = None
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.port = 0

    # --- for the controller, from any thread ---

    def open(self, entrance: Entrance) -> str:
        """Let requests in. Returns the address for them."""
        self._start()
        self._entrances[entrance.id] = entrance
        return self.address(entrance.id)

    def address(self, endpoint_id: str) -> str:
        return f"http://{HOST}:{self.port}/e/{endpoint_id}/v1"

    def lead_to(
        self, entrance: Entrance, turns: Turns[Upstream] | None, adapter: str | None
    ) -> None:
        """From now on, new requests take their turn there."""
        entrance.turns, entrance.adapter = turns, adapter
        entrance.is_asleep, entrance.problem = False, None
        self._tell()

    def change(self, turns: Turns[Upstream], servers: Sequence[Upstream]) -> None:
        """These servers answer now. Requests that are running end where they are."""
        turns.change(servers)
        self._on_loop(turns.go_on)
        self._tell()

    def close(self, entrance: Entrance, reason: str) -> None:
        entrance.closed_because, entrance.is_asleep = reason, False
        self._tell()

    def forget(self, endpoint_id: str) -> None:
        self._entrances.pop(endpoint_id, None)

    def stop(self, seconds: float = 5.0) -> None:
        with self._lock:
            server, thread = self._server, self._thread
            self._server = self._thread = None
        for entrance in list(self._entrances.values()):
            self.close(entrance, "The app is closing.")
        if server and thread:
            server.should_exit = True
            thread.join(seconds)
            server.force_exit = True
            thread.join(seconds)

    def _tell(self) -> None:
        if self._changed:
            self._on_loop(self._changed.set)

    def _on_loop(self, work: Callable[[], None]) -> None:
        if self._loop and not self._loop.is_closed():
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(work)

    # --- the thread ---

    def _start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            listener = _listen()
            self.port = listener.getsockname()[1]
            self._server = _Server(
                uvicorn.Config(
                    self,
                    log_config=None,
                    access_log=False,
                    server_header=False,
                    lifespan="off",
                    ws="none",
                    proxy_headers=False,
                    timeout_keep_alive=75,
                    timeout_graceful_shutdown=2,
                )
            )
            self._thread = threading.Thread(
                target=self._run, args=(self._server, listener), name="serving-door", daemon=True
            )
            self._thread.start()

    def _run(self, server: _Server, listener: socket.socket) -> None:
        async def main() -> None:
            self._loop = asyncio.get_running_loop()
            self._changed = asyncio.Event()
            async with self._make_client() as self._client:
                await server.serve(sockets=[listener])

        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(main())

    # --- one request ---

    async def __call__(self, scope: Message, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        answer = _Answer(send)
        try:
            await self._handle(scope, receive, answer)
        except CallerGoneError:
            pass
        except Refusal as refusal:
            await answer.whole(refusal.status, refusal.body, refusal.headers)
        except httpx.HTTPError as error:
            log.warning("A model server broke off an answer: %s", type(error).__name__)
            if answer.started:
                raise  # The caller sees that the answer is not complete.
            broken = Refusal(
                502, "server_failed", "The model server stopped during this answer. Try again."
            )
            await answer.whole(broken.status, broken.body, {})

    async def _handle(self, scope: Message, receive: Receive, answer: _Answer) -> None:
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        entrance, operation, is_own = self._find(scope["path"], headers)
        entrance.last_used = time.monotonic()
        if operation == MODELS:
            if scope["method"] != "GET":
                raise Refusal(405, "method", "Use GET to list the models.")
            model = {"id": entrance.model_name, "object": "model", "owned_by": "this computer"}
            await answer.whole(200, json.dumps({"object": "list", "data": [model]}).encode(), {})
            return
        if operation not in OPEN:
            raise Refusal(
                404,
                "closed",
                "This route is closed. Only the app itself can manage the model server.",
            )
        if scope["method"] != "POST":
            raise Refusal(405, "method", "Use POST for this request.")
        if entrance.is_asleep:
            raise self._wake(entrance)
        body = _parse(await _read(receive, headers))
        watch = None
        if entrance.live and operation != COUNT and not is_own:
            watch = self._watch(*entrance.live, headers.get("x-request-id"))
        entrance.open_requests += 1
        try:
            await _until_caller_leaves(
                receive, self._check_and_forward(entrance, operation, body, answer, watch)
            )
        finally:
            entrance.open_requests -= 1
            entrance.last_used = time.monotonic()
            if watch:
                watch.end()

    async def _check_and_forward(
        self,
        entrance: Entrance,
        operation: str,
        body: dict[str, Any],
        answer: _Answer,
        watch: Watch | None,
    ) -> None:
        if watch:
            try:
                await watch.question(body)
            except NotTextError:
                raise Refusal(
                    400,
                    "guardrail_text_only",
                    "This model has guardrails, so send text, not tokens.",
                ) from None
            except StoppedError as stopped:
                # Not a 5xx: then the gateway would ask the next model, which has no guardrails.
                await answer.whole(400, refusal(stopped), {})
                return
        await self._forward(entrance, operation, body, answer, watch)

    def _find(self, path: str, headers: dict[str, str]) -> tuple[Entrance, str, bool]:
        # A web page can point its own name at 127.0.0.1. It still sends that name here.
        if headers.get("host") != f"{HOST}:{self.port}":
            raise Refusal(403, "host", "This address answers only to programs on this computer.")
        _, _, rest = path.partition("/e/")
        endpoint_id, _, operation = rest.partition("/")
        entrance = self._entrances.get(endpoint_id)
        given = headers.get("authorization", "").removeprefix("Bearer ").encode()
        # The same answer for a wrong key and for an endpoint that is not there.
        expected = entrance.key if entrance else secrets.token_urlsafe(32)
        own = entrance.own_key if entrance else secrets.token_urlsafe(32)
        is_own = secrets.compare_digest(given, own.encode())
        is_right = secrets.compare_digest(given, expected.encode())
        if not (is_right or is_own) or entrance is None:
            raise Refusal(401, "key", "The key for this model server is missing or wrong.")
        return entrance, operation, is_own

    async def _forward(
        self,
        entrance: Entrance,
        operation: str,
        body: dict[str, Any],
        answer: _Answer,
        watch: Watch | None,
    ) -> None:
        arrived = time.monotonic()
        until = arrived + self._hold_seconds
        if entrance.most_wait is not None:
            until = min(until, arrived + entrance.most_wait)
        while True:
            turns = await self._ready(entrance, until)
            adapter = entrance.adapter
            try:
                async with self._turn(turns, entrance, operation, arrived) as upstream:
                    try:
                        await self._ask(
                            upstream, adapter, entrance, operation, body, answer, watch, arrived
                        )
                        return
                    except httpx.ConnectError:
                        # The server is gone, and has not seen this request. Its successor gets
                        # it. A request that it did see could be what made it fall over.
                        if time.monotonic() > until:
                            raise
            except GoneError:
                pass
            except TooLongError:
                turns.answered(time.monotonic() - arrived)
                raise Refusal(
                    429,
                    "busy",
                    "More questions wait for this model than it can answer in time. Try again in "
                    f"{BUSY_SECONDS} seconds, or ask another model.",
                    retry_after=str(BUSY_SECONDS),
                ) from None
            await asyncio.sleep(0.1)

    @contextlib.asynccontextmanager
    async def _turn(
        self, turns: Turns[Upstream], entrance: Entrance, operation: str, arrived: float
    ) -> AsyncGenerator[Upstream]:
        if operation == COUNT:
            # Counting needs no turn, because the model does not calculate anything for it.
            if (upstream := turns.any(entrance.adapter)) is None:
                raise GoneError
            yield upstream
            return
        left = None
        if entrance.most_wait is not None:
            left = max(0.0, entrance.most_wait - (time.monotonic() - arrived))
        is_live = entrance.live is not None
        async with turns.turn(entrance.adapter, is_live=is_live, most_wait=left) as upstream:
            yield upstream

    async def _ready(self, entrance: Entrance, until: float) -> Turns[Upstream]:
        assert self._changed is not None
        while True:
            if entrance.closed_because:
                raise Refusal(503, "stopped", entrance.closed_because)
            if entrance.turns and entrance.turns.places:
                return entrance.turns
            if entrance.is_asleep:
                raise self._wake(entrance)
            left = until - time.monotonic()
            if left <= 0:
                raise Refusal(
                    503, "loading", "The model is still loading. Try again soon.", retry_after="10"
                )
            self._changed.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), min(left, 0.5))

    def _wake(self, entrance: Entrance) -> Refusal:
        """It starts, and nobody has to wait at the door for minutes."""
        self.on_call(entrance.id)
        if entrance.problem:
            text = f"The model could not start. {entrance.problem} The app tries again now."
        else:
            text = (
                "The model is starting, because nobody used it for a while. A large model needs "
                f"some minutes. Try again in {STARTING_SECONDS} seconds."
            )
        return Refusal(503, "starting", text, retry_after=str(STARTING_SECONDS))

    async def _ask(
        self,
        upstream: Upstream,
        adapter: str | None,
        entrance: Entrance,
        operation: str,
        body: dict[str, Any],
        answer: _Answer,
        watch: Watch | None,
        arrived: float,
    ) -> None:
        assert self._client is not None
        waited = time.monotonic() - arrived
        prepared = upstream.prepare({**body, "model": entrance.model_name}, adapter)
        async with upstream.answer(self._client, operation, prepared) as reply:
            headers = {k: v for k, v in reply.headers.items() if k in _PASSED_ON}
            pieces = reply.aiter_raw()
            in_pieces = headers.get("content-type", "").startswith("text/event-stream")
            if entrance.live and entrance.turns and reply.status_code == 200:
                if in_pieces:
                    pieces = _timed(pieces, entrance.turns, arrived)
                elif operation != COUNT:
                    # How long the model writes says nothing about the first word.
                    entrance.turns.answered(waited)
            if watch and reply.status_code == 200:
                if not in_pieces:
                    await answer.whole(200, await watch.whole(await reply.aread()), headers)
                    return
                pieces = watch.stream(pieces)
            await answer.start(reply.status_code, headers)
            async for chunk in pieces:
                await answer.write(chunk)
            await answer.end()


async def _timed(
    pieces: AsyncIterator[bytes], turns: Turns[Upstream], arrived: float
) -> AsyncGenerator[bytes]:
    is_first = True
    async for piece in pieces:
        if is_first:
            turns.answered(time.monotonic() - arrived)
            is_first = False
        yield piece


class _Server(uvicorn.Server):
    """It shares the process with the engine, so it leaves the signals alone."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


class _Answer:
    def __init__(self, send: Send) -> None:
        self._send = send
        self.started = False

    async def start(self, status: int, headers: dict[str, str]) -> None:
        self.started = True
        pairs = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()]
        await self._send({"type": "http.response.start", "status": status, "headers": pairs})

    async def write(self, data: bytes) -> None:
        await self._send({"type": "http.response.body", "body": data, "more_body": True})

    async def end(self) -> None:
        await self._send({"type": "http.response.body", "body": b"", "more_body": False})

    async def whole(self, status: int, data: bytes, headers: dict[str, str]) -> None:
        fixed = {"content-type": "application/json", "content-length": str(len(data))}
        await self.start(status, fixed | headers)
        await self._send({"type": "http.response.body", "body": data, "more_body": False})


async def _read(receive: Receive, headers: dict[str, str]) -> bytes:
    length = headers.get("content-length", "0")
    pieces, size = [], int(length) if length.isdigit() else 0
    if size <= MAX_BODY_BYTES:
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                raise CallerGoneError
            pieces.append(message.get("body", b""))
            size += len(pieces[-1])
            if size > MAX_BODY_BYTES or not message.get("more_body"):
                break
    if size > MAX_BODY_BYTES:
        raise Refusal(413, "too_large", "This request is too large.")
    return b"".join(pieces)


def _parse(data: bytes) -> dict[str, Any]:
    try:
        body = json.loads(data)
    except ValueError:
        raise Refusal(400, "json", "The request is not valid JSON.") from None
    if not isinstance(body, dict):
        raise Refusal(400, "json", "The request must be a JSON object.")
    for name in CONTROLS:
        if name in body:
            raise Refusal(
                403, "adapter", f"“{name}” is refused. Only the app itself chooses adapters."
            )
    return body


async def _until_caller_leaves(receive: Receive, work: Awaitable[None]) -> None:
    """End the work when the caller hangs up, so that the model does not write for nobody."""

    async def gone() -> None:
        while (await receive())["type"] != "http.disconnect":
            pass

    working, leaving = asyncio.ensure_future(work), asyncio.ensure_future(gone())
    try:
        await asyncio.wait({working, leaving}, return_when=asyncio.FIRST_COMPLETED)
        if not working.done():
            working.cancel()
            await asyncio.wait({working})
            raise CallerGoneError
        working.result()
    finally:
        leaving.cancel()
        if not working.done():
            working.cancel()


def _listen() -> socket.socket:
    # Without the name of the protocol, asyncio leaves a delay for small packets on.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    if sys.platform == "win32":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    listener.bind((HOST, 0))
    listener.listen(256)
    listener.setblocking(False)
    return listener

"""The address for scripts: `http://127.0.0.1:17861`.

It passes a call to the same app that answers the screens, so every gate and every entry in the activity log is
the same. Before that, a call has to pass here:

1. It names this address. A web page that points its own name at this computer still sends that name.
2. It does not come from a browser. Browsers say so by themselves, and a page cannot change that.
3. It carries a key that works.
4. It is not too fast, and the route is not only for the app itself.
5. The key of an agent opens only the routes in `agents/rules.py`, and some of them only after a yes of a person.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import sys
import threading
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from contextvars import ContextVar
from typing import Protocol

import anyio
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import Message, Receive, Scope, Send

from nx_engine.contracts.api import (
    AccessState,
    ApiKey,
    InternalRouteError,
    KeyKind,
    KeyMissingError,
    TooFastError,
    WebPageRefusedError,
    WrongAddressError,
)
from nx_engine.core.errors import AppError
from nx_engine.core.web import problem_from
from nx_engine.modules.api.agents import rules
from nx_engine.modules.api.agents.errands import AskFirstError, PersonNeededError, digest_of
from nx_engine.modules.api.limits import MOST_OPEN, Bucket
from nx_engine.modules.api.reference import InternalRoutes, for_scripts, routes_of

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
DESCRIPTION = "/api/v1/openapi.json"
TRY_AGAIN = 2.0
"""Seconds until the next try, while another program uses the port."""
MOST_DISCARDED = 64 * 1024 * 1024
DISCARD_WITHIN = 10.0
LARGEST_CALL = 1_000_000
_FROM_BROWSER = ("origin", "sec-fetch-site", "sec-fetch-mode")
"""Browsers add these themselves: https://fetch.spec.whatwg.org/#origin-header and
https://w3c.github.io/webappsec-fetch-metadata/#framework. No script can set them on a page."""
_KEY_ID = b"x-nx-key-id"
"""Tells the app which key a call came with, for example for a limit of each key. It never comes from outside."""


_answering: ContextVar[Door | None] = ContextVar("api_answering", default=None)
"""The door whose call this is."""


class Doorman(Protocol):
    """Knows the keys."""

    def let_in(self, key: str) -> ApiKey:
        """Return the key that this is. Raises `KeyWrongError` and `KeyEndedError`."""
        ...

    def works(self, key_id: str) -> bool: ...

    def remember_use(self, key: ApiKey) -> None: ...

    def note_refusal(
        self, error: AppError, origin: str | None, key: ApiKey | None = None
    ) -> None: ...

    def acting_as(self, key: ApiKey) -> AbstractContextManager[None]:
        """Within this block the activity log names the key."""
        ...

    def use_errand(self, digest: str) -> None:
        """Take the yes of a person for one call of an agent. Raises `AskFirstError`."""
        ...


class Door:
    """Runs in a thread of its own, so that many calls of a script do not slow down the screens."""

    def __init__(self, doorman: Doorman, app: FastAPI, token: str, port: int) -> None:
        self._doorman = doorman
        self._app = app
        self._token = token
        self.port = port
        self.state = AccessState.STARTING
        self._settled = threading.Event()
        self._ending = threading.Event()
        self._server: _Server | None = None
        self._speeds: dict[str, _Speed] = {}
        self._strangers = Bucket()
        self._routes: InternalRoutes | None = None
        self._thread = threading.Thread(target=self._run, name="api-door", daemon=True)

    @property
    def address(self) -> str:
        return address_of(self.port)

    # --- for the service, from any thread ---

    def open(self, wait_seconds: float = 3.0) -> None:
        """Return when scripts can call, or when it is clear that the port is taken."""
        self._thread.start()
        self._settled.wait(wait_seconds)

    def close(self, wait_seconds: float = 5.0) -> None:
        self._ending.set()
        if self._server:
            self._server.should_exit = True
        if _answering.get() is self:
            return  # A script opens another workspace. Its own call cannot wait for its own end.
        self._thread.join(wait_seconds)
        if self._server:
            self._server.force_exit = True
        self._thread.join(wait_seconds)
        self.state = AccessState.OFF

    # --- the thread ---

    def _run(self) -> None:
        while not self._ending.is_set():
            try:
                # Before anybody can call, so that no call waits for it.
                self._routes = self._routes or InternalRoutes(routes_of(self._app))
                self._serve(_listen(self.port))
            except OSError as error:
                if self.state is not AccessState.PORT_TAKEN:
                    log.warning("Port %d is taken: %s", self.port, error)
                self.state = AccessState.PORT_TAKEN
                self._settled.set()
            except Exception:
                log.exception("The address for scripts stopped. It starts again.")
                self.state = AccessState.STARTING
            self._ending.wait(TRY_AGAIN)

    def _serve(self, listener: socket.socket) -> None:
        def started() -> None:
            self.state = AccessState.RUNNING
            self._settled.set()

        config = uvicorn.Config(
            self,
            log_config=None,
            access_log=False,
            server_header=False,
            lifespan="off",
            ws="none",
            proxy_headers=False,
            timeout_graceful_shutdown=2,
        )
        self._server = _Server(config, started)
        self._server.should_exit = self._ending.is_set()
        asyncio.run(self._server.serve(sockets=[listener]))

    # --- one call ---

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        body = _Body(receive)
        key = None
        try:
            key = self._check(scope, headers)
            speed = self._speeds.setdefault(key.id, _Speed())
            speed.check()
            await run_in_threadpool(self._doorman.remember_use, key)
            if self._routes is None or self._routes.has(scope["method"], scope["path"]):
                raise InternalRouteError
            if key.kind is KeyKind.AGENT:
                await self._check_agent(key, scope, body)
        except AppError as error:
            await self._refuse(error, headers, scope, body, send, key)
            return
        with speed.one_more(), self._doorman.acting_as(key):
            if scope["path"] == DESCRIPTION and scope["method"] == "GET":
                shown = await run_in_threadpool(for_scripts, self._app, self.address)
                await JSONResponse(shown)(scope, body, send)
                return
            await self._pass_on(key, scope, body, send)

    def _check(self, scope: Scope, headers: Headers) -> ApiKey:
        try:
            if headers.get("host") != f"{HOST}:{self.port}":
                raise WrongAddressError(self.address)
            if any(name in headers for name in _FROM_BROWSER):
                raise WebPageRefusedError
            kind, _, key = headers.get("authorization", "").partition(" ")
            if kind.lower() != "bearer" or not key.strip():
                raise KeyMissingError
            return self._doorman.let_in(key.strip())
        except AppError:
            # Trying again and again without a key that works slows nobody else down.
            if wait := self._strangers.take():
                raise TooFastError("Too many calls came without a key that works.", wait) from None
            raise

    async def _check_agent(self, key: ApiKey, scope: Scope, body: _Body) -> None:
        """Raises `PersonNeededError` and `AskFirstError`."""
        method, path = scope["method"], scope["path"]
        found = rules.find(method, path)
        if found is None:
            raise PersonNeededError
        if found.route not in rules.AFTER_A_YES:
            return
        content = await body.whole()
        try:
            sent = json.loads(content) if content else None
        except ValueError:
            raise AskFirstError from None  # nobody can have said yes to that
        if rules.needs_a_yes(found.route, sent):
            query = scope["query_string"].decode("latin-1")
            digest = digest_of(method, f"{path}?{query}" if query else path, sent)
            with self._doorman.acting_as(key):
                await run_in_threadpool(self._doorman.use_errand, digest)

    async def _refuse(
        self,
        error: AppError,
        headers: Headers,
        scope: Scope,
        body: _Body,
        send: Send,
        key: ApiKey | None,
    ) -> None:
        if not isinstance(error, TooFastError | InternalRouteError | AskFirstError):
            await run_in_threadpool(self._doorman.note_refusal, error, headers.get("origin"), key)
        # Somebody who still sends a file does not read an answer that comes too early.
        await body.discard()
        answer = problem_from(error)
        assert answer is not None
        if isinstance(error, TooFastError):
            answer.headers["Retry-After"] = str(error.wait_seconds)
        elif error.status == 401:
            answer.headers["WWW-Authenticate"] = "Bearer"
        await answer(scope, body, send)

    async def _pass_on(self, key: ApiKey, scope: Scope, receive: Receive, send: Send) -> None:
        """Let the app answer, as if a screen had asked."""
        inside = {
            **scope,
            "headers": [
                *(pair for pair in scope["headers"] if pair[0] not in (b"authorization", _KEY_ID)),
                (b"authorization", f"Bearer {self._token}".encode()),
                (_KEY_ID, key.id.encode()),
            ],
        }
        _answering.set(self)  # only in the task of this call
        with anyio.CancelScope() as whole:

            async def watched(message: Message) -> None:
                # An answer can go on for hours, such as the live events. It ends with its key.
                if message.get("more_body") and not self._doorman.works(key.id):
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                    whole.cancel()
                    return
                await send(message)

            await self._app(inside, receive, watched)


class _Speed:
    """The calls of one key."""

    def __init__(self) -> None:
        self._bucket = Bucket()
        self._open = 0

    def check(self) -> None:
        if self._open >= MOST_OPEN:
            raise TooFastError(f"{MOST_OPEN} calls with this key are still being answered.", 1)
        if wait := self._bucket.take():
            raise TooFastError("This key sends more calls than the app can answer.", wait)

    @contextlib.contextmanager
    def one_more(self) -> Generator[None]:
        self._open += 1
        try:
            yield
        finally:
            self._open -= 1


class _Server(uvicorn.Server):
    """It shares the process with the engine, so it leaves the signals alone."""

    def __init__(self, config: uvicorn.Config, when_started: Callable[[], None]) -> None:
        super().__init__(config)
        self._when_started = when_started

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        self._when_started()

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def address_of(port: int) -> str:
    return f"http://{HOST}:{port}"


class _Body:
    """What a call sends. The door can read it first, and the app still gets all of it."""

    def __init__(self, receive: Receive) -> None:
        self._receive = receive
        self._again: bytes | None = None
        self._ended = False

    async def __call__(self) -> Message:
        if self._again is not None:
            content, self._again = self._again, None
            return {"type": "http.request", "body": content, "more_body": False}
        message = await self._receive()
        self._ended = not message.get("more_body")
        return message

    async def whole(self) -> bytes:
        """All of it. A call that waits for a yes is small, so nobody can have allowed a large one."""
        content = bytearray()
        while not self._ended:
            content.extend((await self()).get("body", b""))
            if len(content) > LARGEST_CALL:
                raise AskFirstError
        self._again = bytes(content)
        return self._again

    async def discard(self) -> None:
        size = 0
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(DISCARD_WITHIN):
                while not self._ended and size <= MOST_DISCARDED:
                    size += len((await self()).get("body", b""))


def _listen(port: int) -> socket.socket:
    """Take the port, or raise `OSError`."""
    # On Windows and macOS two programs can hold one port at different addresses of this computer.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((HOST, port)) == 0:  # egress: asks only this computer who has the port
            raise OSError(f"another program answers at port {port}")
    # Without the name of the protocol, asyncio leaves a delay for small packets on.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    try:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST, port))
        listener.listen(256)
    except OSError:
        listener.close()
        raise
    listener.setblocking(False)
    return listener

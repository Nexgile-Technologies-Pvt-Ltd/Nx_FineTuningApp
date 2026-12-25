"""The door of the team server: no request gets in without an open session.

It is plain ASGI and stands in front of the whole app, so that a new route is behind it without
anybody having to think of it. The desktop app has the one-time token of the core instead.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection

import anyio
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nx_engine.contracts.security import SecurityError
from nx_engine.core.web import problem_from
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.providers import ROUTES as SIGN_IN
from nx_engine.modules.security.identity.service import IdentityService
from nx_engine.modules.security.identity.sessions import SignedOutError

FOR_SETUP = "/api/v1/security/identity"
"""All that the code for the first setup opens."""
LOOK_AGAIN = 15.0
"""(proposed) Seconds after which an answer that never ends, such as the live events, looks whether
its session is still open."""
BACKGROUND = "x-nx-background"
"""The app sends this header with what it asks by itself, so that an app that nobody uses is
signed out all the same."""

type FindService = Callable[[], IdentityService]


class SetupOnlyError(SecurityError):
    code = "security.setup_code_not_allowed"
    next_step = "Finish the setup of the login, then sign in."


class Gate:
    def __init__(
        self, app: ASGIApp, *, identity: FindService, always_open: Collection[str] = ()
    ) -> None:
        self._app = app
        self._identity = identity
        self._always_open = frozenset(always_open)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        if scope["type"] != "http":  # the app has no web sockets
            await send({"type": "websocket.close", "code": 1008})
            return
        path: str = scope["path"]
        if path in self._always_open or _is_within(path, SIGN_IN):
            await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        token = _token(headers)
        try:
            caller = await run_in_threadpool(self._find, token, BACKGROUND not in headers)
            if caller.session_id is None and not _is_within(path, FOR_SETUP):
                raise SetupOnlyError("The setup code only opens the settings of the login.")
        except Exception as error:
            answer = problem_from(error)
            if answer is None:
                raise
            if isinstance(error, SignedOutError):
                answer.headers["www-authenticate"] = "Bearer"
            await answer(scope, receive, send)
            return
        with who.acting(caller), anyio.CancelScope() as whole:
            await self._app(scope, receive, self._watched(send, token, caller, whole))

    def _find(self, token: str, counts_as_use: bool) -> who.Caller:
        return self._identity().caller_with(token, counts_as_use=counts_as_use)

    def _watched(
        self, send: Send, token: str, caller: who.Caller, whole: anyio.CancelScope
    ) -> Send:
        """Ends an answer that goes on after its session has ended."""
        looked = time.monotonic()

        async def watched(message: Message) -> None:
            nonlocal looked
            if (
                caller.session_id is not None
                and message["type"] == "http.response.body"
                and message.get("more_body")
                and time.monotonic() - looked >= LOOK_AGAIN
            ):
                looked = time.monotonic()
                try:
                    await run_in_threadpool(self._find, token, False)
                except SignedOutError:
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                    whole.cancel()
                    return
            await send(message)

        return watched


def _token(headers: Headers) -> str:
    kind, _, token = headers.get("authorization", "").partition(" ")
    return token.strip() if kind.lower() == "bearer" else ""


def _is_within(path: str, place: str) -> bool:
    return path == place or path.startswith(f"{place}/")

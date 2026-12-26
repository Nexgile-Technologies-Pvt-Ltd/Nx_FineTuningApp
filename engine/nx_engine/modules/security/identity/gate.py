"""The door of the team server: no request gets in without an open session and the right for it.

It is plain ASGI and stands in front of every route, so that a new one is behind it without
anybody having to think of it. The desktop app has the one-time token of the core instead.

    app.add_middleware(Gate, always_open=("/api/v1/core/health",))
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Collection
from dataclasses import replace
from typing import Final

import anyio
from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    Right,
    RightRequiredError,
    SecurityError,
)
from nx_engine.core.api import routes_of
from nx_engine.core.errors import NotFoundError
from nx_engine.core.web import problem_from
from nx_engine.modules.security.identity import (
    events,
    places,
    rights,
    service_accounts,
    who,
)
from nx_engine.modules.security.identity.providers import ROUTES as SIGN_IN
from nx_engine.modules.security.identity.routes import SCIM_PLACE
from nx_engine.modules.security.identity.scim import routes as scim_routes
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
DESCRIPTION = "/api/v1/openapi.json"
"""The list of all routes, which is not in the list itself."""
OPEN_PAGES: Final = frozenset({"/api/v1/projects/messages/open"})
"""Pages for a browser that nobody has signed in with. They show nothing of the server."""
STAYS_OPEN: Final = ("/api/v1/security", "/api/v1/core/status", events.PATH, DESCRIPTION)
"""While the key of the server is locked. Nothing here shows a document, a dataset or a model."""
NOBODY: Final = who.Caller(
    actor=Actor(kind=ActorKind.USER, name="Not signed in"), session_id=None, grants=(), ends_at=None
)

type FindService = Callable[[], IdentityService]


class SetupOnlyError(SecurityError):
    code = "security.setup_code_not_allowed"
    next_step = "Finish the setup of the login, then sign in."


class LoginServiceOnlyError(SecurityError):
    code = "security.sync_token_not_allowed"
    next_step = "Check the address that your login service has for this app."


class UnclearRightError(SecurityError):
    """A mistake in the app: `tests/test_rights.py` finds it before anybody gets it."""

    code = "security.route_not_allowed"
    next_step = "Tell the people who run the server."


class Gate:
    def __init__(
        self,
        app: ASGIApp,
        *,
        identity: FindService,
        always_open: Collection[str] = (),
        closed: Callable[[], SecurityError | None] = lambda: None,
    ) -> None:
        """`closed` says why the server shows nothing now, for example because the customer has taken back its
        key. Only `STAYS_OPEN` answers then."""
        self._app = app
        self._identity = identity
        self._closed = closed
        self._always_open = frozenset(always_open)
        self._routes: rights.Routes | None = None
        self._lock = threading.Lock()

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
        if path in OPEN_PAGES and scope["method"] == "GET":
            with who.acting(NOBODY):  # so it could not find anything of a project either
                await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        token = _token(headers)
        try:
            caller, route = await run_in_threadpool(
                self._let_in, scope, token, BACKGROUND not in headers
            )
            if route in places.NAMED and not self._identity().manages(caller):
                receive = await places.refuse_places(route, receive)
        except Exception as error:
            within = _is_within(path, SCIM_PLACE)
            answer = scim_routes.error_answer(error) if within else problem_from(error)
            if answer is None:
                raise
            if isinstance(error, SignedOutError):
                answer.headers["www-authenticate"] = "Bearer"
            await answer(scope, receive, send)
            return
        with who.acting(caller), anyio.CancelScope() as whole:
            await self._app(scope, receive, self._watched(send, token, caller, whole, path))

    def _let_in(self, scope: Scope, token: str, counts_as_use: bool) -> tuple[who.Caller, str]:
        """Who is calling, with the projects in which they may do this, and the route."""
        caller, path = self._find(token, counts_as_use), scope["path"]
        if (why := self._closed()) and not any(_is_within(path, it) for it in STAYS_OPEN):
            raise type(why)(why.detail, next_step=why.next_step)
        if caller.provider_id is not None:
            if not _is_within(path, SCIM_PLACE):
                raise LoginServiceOnlyError("This token only sends people and groups.")
            return caller, path
        if caller.session_id is None and caller.service_key is None:
            if not _is_within(path, FOR_SETUP):
                raise SetupOnlyError("The setup code only opens the settings of the login.")
            return caller, path
        if path == DESCRIPTION:
            return caller, path
        meant = self._routes_of(scope["app"]).matching(scope["method"], path)
        if not meant:
            raise NotFoundError(
                "There is nothing at this address.", next_step="Update the app, then try again."
            )
        reach = rights.EVERYWHERE
        for route, need in meant:
            if need is None:
                raise UnclearRightError("Nobody said who may use this part of the server.")
            try:
                reach &= rights.check(need, caller.grants)
                if (
                    caller.service_key
                    and f"{scope['method']} {route}" in service_accounts.FOR_PEOPLE
                ):
                    raise service_accounts.PersonNeededError("Only a person can decide this.")
            except (
                RightRequiredError, rights.DesktopOnlyError, service_accounts.PersonNeededError,
            ):  # fmt: skip
                with who.acting(caller):
                    self._identity().note_refusal(caller, scope["method"], route, need)
                raise
        if caller.emergency and (counts_as_use or scope["method"] != "GET"):
            with who.acting(caller):
                self._identity().emergency.note_request(scope["method"], path)
        return replace(caller, reach=reach), f"{scope['method']} {meant[0][0]}"

    def _routes_of(self, app: FastAPI) -> rights.Routes:
        with self._lock:
            if self._routes is None:
                self._routes = rights.Routes(routes_of(app))
            return self._routes

    def _find(self, token: str, counts_as_use: bool) -> who.Caller:
        return self._identity().caller_with(token, counts_as_use=counts_as_use)

    def _watched(
        self, send: Send, token: str, caller: who.Caller, whole: anyio.CancelScope, path: str
    ) -> Send:
        """Ends an answer that goes on after its session has ended, and leaves out of the live
        events what belongs to other projects."""
        looked = time.monotonic()
        ours = events.OnlyOurs() if path == events.PATH else None

        async def watched(message: Message) -> None:
            nonlocal looked, caller, ours
            if (
                (caller.session_id is not None or caller.service_key is not None)
                and message["type"] == "http.response.body"
                and message.get("more_body")
                and time.monotonic() - looked >= LOOK_AGAIN
            ):
                looked = time.monotonic()
                try:
                    now = await run_in_threadpool(self._find, token, False)
                except SignedOutError:
                    now = None
                if now is None or (caller.emergency and not now.emergency and ours is None):
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                    whole.cancel()
                    return
                if ours is not None and now.grants != caller.grants:
                    caller = replace(now, reach=rights.reach_of(now.grants, Right.LOOK))
                    ours = events.OnlyOurs()
            if ours is not None and message.get("body"):
                left = await run_in_threadpool(_only, ours, caller, message["body"])
                message = {**message, "body": left}
            await send(message)

        return watched


def _only(ours: events.OnlyOurs, caller: who.Caller, chunk: bytes) -> bytes:
    with who.acting(caller):
        return ours(chunk)


def _token(headers: Headers) -> str:
    kind, _, token = headers.get("authorization", "").partition(" ")
    return token.strip() if kind.lower() == "bearer" else ""


def _is_within(path: str, place: str) -> bool:
    return path == place or path.startswith(f"{place}/")

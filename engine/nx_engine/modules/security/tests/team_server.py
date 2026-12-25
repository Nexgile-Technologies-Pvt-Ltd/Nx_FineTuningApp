"""The team server without a login service: a token names a person, and tests give them roles."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send

from nx_engine.contracts.security import Actor, ActorKind
from nx_engine.core.api import create_app
from nx_engine.core.host import Host
from nx_engine.core.settings import Settings
from nx_engine.modules.security.identity.roles import EVERY_PROJECT, Grant, Role
from nx_engine.modules.security.identity.sessions import SignedOutError
from nx_engine.modules.security.identity.who import Caller
from nx_engine.modules.security.service import Gate, for_workspace

ADDRESS = "https://nx.example.com"
CLAIMS = "01900000-0000-7000-8000-000000000001"
"""The ID of a project."""
PAYMENTS = "01900000-0000-7000-8000-000000000002"
"""The ID of another project."""


class Token:
    """Plays the change of the core in #29: behind the gate there is no one-time token."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = [it for it in scope["headers"] if it[0] not in (b"authorization", b"host")]
            headers += [
                (b"authorization", f"Bearer {self._token}".encode()),
                (b"host", b"127.0.0.1:80"),
            ]
            scope = {**scope, "headers": headers}
        await self._app(scope, receive, send)


def as_server(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The app as #29 will build it for the team server."""
    monkeypatch.setenv("NX_TEST_SECRET_STORE", "memory")
    monkeypatch.setattr(Host, "mode", "server", raising=False)
    app = create_app(settings)
    app.add_middleware(Token, token=settings.token)
    app.add_middleware(Gate, always_open=("/api/v1/core/health",))
    return app


class TeamServer:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.people: dict[str, tuple[Grant, ...]] = {}

    def add(self, name: str, *roles: tuple[Role, str]) -> str:
        """Somebody with these roles. Their name is also their token."""
        self.people[name] = tuple(Grant(role, project) for role, project in roles)
        return name

    def everywhere(self, name: str, *roles: Role) -> str:
        return self.add(name, *((role, EVERY_PROJECT) for role in roles))

    def ask(self, who: str, method: str, path: str, **more: Any) -> Any:
        return self.client.request(
            method,
            path if path.startswith("/") else f"/api/v1/{path}",
            headers={"authorization": f"Bearer {who}"},
            follow_redirects=False,
            **more,
        )

    def _find(self, token: str, *, counts_as_use: bool = True) -> Caller:
        if token not in self.people:
            raise SignedOutError("Please sign in.")
        return self.caller(token, self.people[token])

    @staticmethod
    def caller(name: str, grants: Sequence[Grant]) -> Caller:
        return Caller(
            actor=Actor(kind=ActorKind.USER, name=name.title(), id=f"id-of-{name}"),
            session_id=f"session-of-{name}",
            grants=grants,
            ends_at=datetime.now(UTC) + timedelta(hours=1),
        )


@contextmanager
def running(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator[TeamServer]:
    with TestClient(app, ADDRESS, raise_server_exceptions=False) as client:
        server = TeamServer(client)
        monkeypatch.setattr(for_workspace().identity, "caller_with", server._find)
        yield server

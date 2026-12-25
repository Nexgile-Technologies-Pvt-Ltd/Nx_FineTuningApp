"""The team server without a login service: a token names a person, and tests give them roles."""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send

from nx_engine.contracts.security import Actor, ActorKind
from nx_engine.core.api import create_app
from nx_engine.core.host import Host
from nx_engine.core.settings import Settings
from nx_engine.modules.security.identity import separation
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
    """Behind the gate there is no token. The app that these tests build still asks for one, because
    a real server also needs object storage. `engine/tests/test_server.py` starts one with both."""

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
            scope["headers"] = (
                headers  # not in a copy: what stands in front looks for the route in there
            )
        await self._app(scope, receive, send)


def with_a_user_of_its_own(address: str) -> str:
    """The same empty database for a user who is no superuser, as the server needs it."""
    url = sa.make_url(address)
    engine = sa.create_engine(url, isolation_level="AUTOCOMMIT", poolclass=sa.NullPool)
    with engine.connect() as connection:
        # Roles belong to the whole PostgreSQL server, so another test may have made it.
        with suppress(sa.exc.DBAPIError):
            connection.exec_driver_sql("CREATE ROLE nx_app_in_tests LOGIN PASSWORD 'made-up'")
        connection.exec_driver_sql(f'ALTER DATABASE "{url.database}" OWNER TO nx_app_in_tests')
    own = url.set(username="nx_app_in_tests", password="made-up")
    return own.render_as_string(hide_password=False)


def as_server(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The app with the login in front. Without PostgreSQL the projects are not
    separate, so `test_separation.py` always asks for it."""
    if settings.database_url:
        own = with_a_user_of_its_own(settings.database_url)
        settings = replace(settings, database_url=own)
    else:
        monkeypatch.setattr(separation, "set_up", lambda *_: None)
    monkeypatch.setenv("NX_TEST_SECRET_STORE", "memory")
    monkeypatch.setattr(Host, "mode", "server", raising=False)
    app = create_app(settings)
    app.add_middleware(Token, token=settings.token)
    app.add_middleware(Gate, always_open=("/api/v1/core/health",))
    return app


def id_of(name: str) -> str:
    """The ID of a person whom `TeamServer.add` has made."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{name}.example.com"))


class TeamServer:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.people: dict[str, tuple[Grant, ...]] = {}
        self.programs: set[str] = set()
        """These came in with the key of a service account."""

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
        caller = self.caller(token, self.people[token])
        if token in self.programs:
            actor = replace(caller.actor, kind=ActorKind.AGENT)
            return replace(caller, actor=actor, session_id=None, service_key="made-up")
        return caller

    @staticmethod
    def caller(name: str, grants: Sequence[Grant]) -> Caller:
        return Caller(
            actor=Actor(kind=ActorKind.USER, name=name.title(), id=id_of(name)),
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

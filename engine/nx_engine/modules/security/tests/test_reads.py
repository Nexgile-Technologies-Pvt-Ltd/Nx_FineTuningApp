"""Whoever looks at documents, training data, test cases or answers is in the activity log (#187, ADM-4)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nx_engine.contracts.security import (
    LOCAL_USER,
    AuditCategory,
    AuditEntry,
    AuditFilter,
    AuditUnavailableError,
)
from nx_engine.core import db
from nx_engine.core.api import create_app
from nx_engine.core.ids import new_id
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings
from nx_engine.modules.security.audit import reads
from nx_engine.modules.security.audit.reads import Read, read_of
from nx_engine.modules.security.identity.rights import API, needs, written_down
from nx_engine.modules.security.identity.roles import Role
from nx_engine.modules.security.models import AuditRow
from nx_engine.modules.security.service import Reads, for_workspace
from nx_engine.modules.security.tests.one_row_each import Filler, ids_of
from nx_engine.modules.security.tests.team_server import CLAIMS, PAYMENTS, as_server, id_of, running


class Spy:
    """Sees what `read_of` says about each request, also when the answer is an error."""

    seen: ClassVar[list[Read | None]] = []

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def watched(message: Message) -> None:
            if message["type"] == "http.response.start":
                self.seen.append(read_of(scope))
            await send(message)

        await self._app(scope, receive, watched)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    every = frozenset(module.name for module in all_modules())
    return replace(settings, enable_modules=every, disable_modules=frozenset())


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    app.add_middleware(Reads)
    app.add_middleware(Spy)
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(
        app, "http://127.0.0.1:1", headers=headers, raise_server_exceptions=False
    ) as client:
        yield client


@pytest.fixture
def filled(client: TestClient) -> dict[str, str]:
    """A made-up row in each table of the project PAYMENTS, and the ID of each object."""
    filler = Filler()
    with db.session() as session:
        filler.write(session.connection())
    return ids_of(filler.rows)


def shown_texts(client: TestClient) -> Sequence[str]:
    """Every route that shows training content, from the description of the API."""
    paths: Mapping[str, Mapping[str, Any]] = client.app.openapi()["paths"]  # type: ignore[attr-defined]
    return [
        path.removeprefix(API)
        for method, path, need in needs(paths, written_down())
        if method == "GET" and need is not None and need.right in reads.SHOWS_TEXTS
    ]


def entries() -> list[AuditEntry]:
    only = AuditFilter(categories=(AuditCategory.DATA_READ,))
    return list(for_workspace().audit.search(only, limit=200).entries)


def test_every_route_that_shows_such_texts_is_known(client: TestClient) -> None:
    routes = shown_texts(client)
    assert len(routes) > 60
    for route in routes:
        Spy.seen.clear()
        path = "/".join(f"{new_id()}" if it.startswith("{") else it for it in route.split("/"))
        client.get(f"{API}{path}")
        assert [it and it.route for it in Spy.seen] == [route]


def test_every_look_leaves_an_entry(client: TestClient, filled: dict[str, str]) -> None:
    looked = 0
    for route in shown_texts(client):
        parts = [filled.get(it.strip("{}"), "1") if "{" in it else it for it in route.split("/")]
        before = {it.number for it in entries()}
        answer = client.get(f"{API}{'/'.join(parts)}", params={"project_id": PAYMENTS})
        new = [it for it in entries() if it.number not in before]
        if answer.status_code >= 300:
            assert new == [], route
            continue
        looked += 1
        (entry,) = new
        assert entry.actor == LOCAL_USER
        assert entry.object_id and entry.details.get("route", route) == route
    assert looked > 15


def test_what_an_entry_says(client: TestClient, filled: dict[str, str]) -> None:
    route, document = "sources/documents/{document_id}/original", filled["document_id"]
    assert client.get(API + route.format(document_id=document)).status_code == 200
    ask = {"project_id": PAYMENTS}
    assert client.get(f"{API}curation/chunks/items", params=ask).status_code == 200
    one, many = reversed(entries()[:2])
    assert (one.action, one.object_type, one.object_id) == ("data.read", "document", document)
    assert (many.object_type, many.object_id) == ("chunks/items", PAYMENTS)
    assert (one.project_id, many.project_id) == (None, PAYMENTS)
    assert (one.details, many.details) == ({"route": route}, {"route": "curation/chunks/items"})


def test_a_screen_that_asks_again_and_again(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def look(project_id: str) -> int:
        client.get(f"{API}sources/documents", params={"project_id": project_id})
        return len(entries())

    assert [look(PAYMENTS), look(PAYMENTS), look(CLAIMS), look(PAYMENTS)] == [1, 1, 2, 2]
    monkeypatch.setattr(reads, "AGAIN", 0.0)
    assert look(PAYMENTS) == 3, "after an hour, it is a new look"
    client.get(f"{API}sources/documents", params={"project_id": "Mara Beispiel"})
    assert entries()[0].object_id == "all", "no text of an address gets into the log"


def test_a_second_one_in_front_adds_nothing(client: TestClient) -> None:
    """The core puts one in front of the routes, and the gate of a team server another one."""
    twice = TestClient(Reads(client.app), "http://127.0.0.1:1", headers=dict(client.headers))
    assert twice.get(f"{API}sources/documents").status_code == 200
    assert len(entries()) == 1


def test_the_log_cannot_be_written(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reading goes on, and the log says later how many looks are missing."""
    audit = for_workspace().audit

    def fails(*_: Any, **__: Any) -> None:
        raise AuditUnavailableError("The disk is full.")

    with monkeypatch.context() as patch:
        patch.setattr(audit, "record", fails)
        assert client.get(f"{API}sources/documents").status_code == 200
    assert audit.missed_reads == 1


def test_an_expert_who_only_judges_is_in_the_log_too(
    client: TestClient, filled: dict[str, str]
) -> None:
    version = filled["version_id"]
    route = "datasets/versions/{version_id}/support/sample"
    assert client.get(API + route.format(version_id=version)).status_code == 200
    assert (entries()[0].object_id, entries()[0].details) == (version, {"route": route})


def test_on_a_team_server_the_entry_names_the_person(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = replace(settings, enable_modules=frozenset({"security", "sources"}))
    with running(as_server(settings, monkeypatch), monkeypatch) as server:
        server.add("ben", (Role.BUILDER, PAYMENTS))
        server.everywhere("ada", Role.ADMIN)
        for name in ("ben", "ada", "ben"):
            server.ask(name, "GET", "sources/documents", params={"project_id": PAYMENTS})
        with db.read_session() as session:  # `search` shows only what the caller may see
            looks = session.scalars(select(AuditRow).where(AuditRow.action == "data.read")).all()
            assert [(it.actor_id, it.project_id) for it in looks] == [(id_of("ben"), PAYMENTS)]

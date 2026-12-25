from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path

import pytest
from sqlalchemy import make_url

from nx_engine.modules.router.service import RouterService
from nx_engine.testing import new_postgres

from .support import World, free_port, open_database


@pytest.fixture(scope="session")
def server_template() -> Iterator[str | None]:
    """A PostgreSQL database with the tables of the router, to copy. None: the tests use SQLite."""
    if os.environ.get("NX_TEST_DATABASE") != "postgres":
        yield None
        return
    with new_postgres() as address:
        open_database(address).close()
        yield make_url(address).database


@pytest.fixture
def world(tmp_path: Path, server_template: str | None) -> Iterator[World]:
    # A name with a space and accents, as docs/architecture.md asks.
    folder = tmp_path / "Arbeitsbereich für Prüfung"
    folder.mkdir()
    with new_postgres(server_template) if server_template else nullcontext() as server:
        world = World(folder, server)
        yield world
        world.close()


@pytest.fixture
def gateway_port(world: World) -> int:
    """Not the usual port: tests run at the same time, and the app itself may run too."""
    port = free_port()
    world.router.change_listen(port, network_access=False)
    return port


@pytest.fixture(autouse=True)
def no_gateway_from_routes(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """A route starts the gateway. Tests of routes do not need a real one."""
    if "client" in request.fixturenames and "real_gateway" not in request.fixturenames:
        monkeypatch.setattr(RouterService, "start", lambda self: None)

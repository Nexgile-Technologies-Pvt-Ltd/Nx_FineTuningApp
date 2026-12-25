from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from nx_engine.modules.router.service import RouterService

from .support import World, free_port


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    # A name with a space and accents, as docs/architecture.md asks.
    folder = tmp_path / "Arbeitsbereich für Prüfung"
    folder.mkdir()
    world = World(folder)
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

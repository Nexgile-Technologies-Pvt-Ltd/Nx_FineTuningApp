"""Fixtures for the tests of every module. pytest loads this file by itself (see /conftest.py).

- `workspace`: an empty workspace with the tables of all enabled modules. `db.session()` works in it.
- `client`: an HTTP client for the API, already signed in, on that same workspace.
- `fakes`: a registry in which every other module is played by its stand-in.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nx_engine.core import db, registry
from nx_engine.core.api import create_app
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings

BASE_URL = "http://127.0.0.1:8000"
"""The engine answers only to this name, so give it to every `TestClient`."""


def _module_under_test(request: pytest.FixtureRequest) -> frozenset[str]:
    """Enable the module whose tests are running, even when its `module.toml` still hides it."""
    parts = Path(request.path).parts
    names = {module.name for module in all_modules()}
    if "modules" in parts:
        name = parts[parts.index("modules") + 1]
        return frozenset({name} & names)
    return frozenset()


@pytest.fixture
def settings(tmp_path: Path, request: pytest.FixtureRequest) -> Settings:
    """Settings for a test: a folder of its own, and stand-ins for modules that are not enabled."""
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=_module_under_test(request),
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """An HTTP client that is signed in to an engine with an empty workspace."""
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(
        create_app(settings), BASE_URL, headers=headers, raise_server_exceptions=False
    ) as opened:
        yield opened


@pytest.fixture
def workspace(client: TestClient) -> db.Database:
    """An empty workspace. Services can use `db.session()` and `registry.get()` at once."""
    return db.current()


@pytest.fixture
def fakes() -> Iterator[registry.Registry]:
    """A registry in which every module is played by its stand-in. Needs no workspace."""
    before = registry.current()
    active = registry.Registry((), allow_fakes=True)
    registry.use(active)
    yield active
    registry.use(before)

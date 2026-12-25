from __future__ import annotations

from collections.abc import Iterator

import pytest

from nx_engine.core.db import Database

from .support import World


@pytest.fixture
def world(workspace: Database) -> Iterator[World]:
    world = World()
    yield world
    world.sender.close()

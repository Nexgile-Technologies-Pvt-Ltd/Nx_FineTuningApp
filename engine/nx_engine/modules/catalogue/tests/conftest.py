from __future__ import annotations

import pytest

from nx_engine.core.db import Database

from .support import World


@pytest.fixture
def world(workspace: Database) -> World:
    return World()

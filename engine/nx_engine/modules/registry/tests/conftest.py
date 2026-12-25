from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from .support import World


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    # A name with a space and accents, as docs/architecture.md asks.
    folder = tmp_path / "Arbeitsbereich für Prüfung"
    folder.mkdir()
    world = World(folder / "workspace.db")
    yield world
    world.engine.dispose()

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from nx_engine.core.settings import Settings

from .support import World

PLAYED = frozenset({"projects", "sources", "curation", "datasets", "training", "evaluation"})
"""The tests follow the made-up data of these stand-ins, also when the real module is there."""


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return replace(settings, disable_modules=settings.disable_modules | PLAYED)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    # A name with a space and accents, as docs/architecture.md asks.
    folder = tmp_path / "Arbeitsbereich für Prüfung"
    folder.mkdir()
    world = World(folder / "workspace.db")
    yield world
    world.database.close()

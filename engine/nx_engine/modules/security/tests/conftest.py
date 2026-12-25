from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from nx_engine.core.db import Database
from nx_engine.core.modules import read_module


def open_workspace(path: Path) -> Database:
    """A workspace file with the tables of this module only, made by its migrations."""
    database = Database(path)
    database.migrate([read_module(Path(__file__).resolve().parents[1])])
    return database


@pytest.fixture
def workspace_file(tmp_path: Path) -> Path:
    return tmp_path / "Arbeitsbereich Größe" / "workspace.db"


@pytest.fixture
def sessions(workspace_file: Path) -> Iterator[Database]:
    database = open_workspace(workspace_file)
    yield database
    database.close()

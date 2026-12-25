"""The shortcuts that the tests themselves take."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from nx_engine.core import db
from nx_engine.core.modules import CORE, enabled_modules
from nx_engine.core.settings import Settings


def _made(database: db.Database) -> dict[str, str | None]:
    """All tables, indexes and triggers of a SQLite file, with the statement that made each one."""
    with database.engine.connect() as connection:
        found = connection.execute(sa.text("SELECT name, sql FROM sqlite_master"))
        return {name: sql for name, sql in found}


def _rows(database: db.Database, table: str) -> int:
    with database.engine.connect() as connection:
        return connection.scalar(sa.text(f'SELECT count(*) FROM "{table}"')) or 0


def test_a_copied_workspace_is_the_same_as_a_migrated_one(
    settings: Settings, workspace: db.Database, tmp_path: Path
) -> None:
    if workspace.file is None:
        pytest.skip("not run: this is about SQLite")
    migrated = db.Database(tmp_path / "migrated.db")
    for module in (CORE, *enabled_modules(settings.enable_modules, settings.disable_modules)):
        with migrated.engine.connect().execution_options(nx_write=True) as connection:
            db._migrate(module, connection)
    try:
        assert _made(workspace) == _made(migrated)
        # What the migrations themselves wrote is there too, and not only the tables.
        filled = [it for it in _made(migrated) if it.startswith("alembic_version")]
        assert filled
        assert all(_rows(workspace, it) == _rows(migrated, it) == 1 for it in filled)
    finally:
        migrated.close()

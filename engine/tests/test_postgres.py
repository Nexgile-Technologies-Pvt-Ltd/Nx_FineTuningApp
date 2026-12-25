"""The tables of every module on SQLite and on PostgreSQL, so that the team server (R2) needs no rewrite."""

import importlib
import re
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from nx_engine.core import db
from nx_engine.core.db import TYPES, Database, UtcDateTime, metadata_for
from nx_engine.core.modules import CORE, ModuleInfo, all_modules
from sqlalchemy.dialects import postgresql

MODULES = [module for module in (CORE, *all_modules()) if any(module.migrations.glob("*.py"))]


@pytest.fixture(params=["sqlite", "postgres"])
def database(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Database]:
    """An empty database of each kind."""
    source: Path | sa.URL = tmp_path / "test.db"
    if request.param == "postgres":
        source = sa.make_url(request.getfixturevalue("empty_postgres"))
    opened = Database(source)
    yield opened
    opened.close()


def test_the_migrations_make_the_tables_that_the_models_describe(database: Database) -> None:
    """Runs all migrations, and finds a change in a `models.py` that has no migration."""
    database.migrate(all_modules())
    assert database.pending(all_modules()) == []
    problems = []
    for module in MODULES:
        problems += [f"{module.name}: {change}" for change in differences(database, module)]
    assert problems == [], "run `uv run nx migration <module> <what changes>`"


def differences(database: Database, module: ModuleInfo) -> list[object]:
    def ours(name: str | None, kind: str, _parents: object) -> bool:
        return kind != "table" or (name or "").startswith(f"{module.name}_")

    with database.engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={
                "include_name": ours,
                "version_table": f"alembic_version_{module.name}",
                "compare_type": False,
            },
        )
        metadata = importlib.import_module(f"{module.package}.models").Base.metadata
        return list(compare_metadata(context, metadata))


def test_the_shared_types_come_back_as_they_were(database: Database) -> None:
    metadata = metadata_for("test")
    table = sa.Table(
        "test_types",
        metadata,
        sa.Column("id", TYPES[int], primary_key=True, autoincrement=False),
        sa.Column("text", TYPES[str]),
        sa.Column("at", UtcDateTime()),
        sa.Column("data", sa.JSON()),
        sa.Column("raw", sa.LargeBinary()),
    )
    values = {
        "id": 2**63 - 1,
        "text": "Größe 🙂\n" * 100_000,
        "at": datetime(2026, 3, 29, 1, 30, 0, 123456, tzinfo=UTC),
        "data": {"a": [1, None, "ü"], "big": 2**60},
        "raw": bytes(range(256)),
    }
    with database.session() as session:
        metadata.create_all(session.connection())
        session.execute(table.insert(), values)
    with database.read_session() as session:
        assert dict(session.execute(sa.select(table)).one()._mapping) == values


def test_a_row_that_is_there_already_can_be_skipped_or_changed(database: Database) -> None:
    metadata = metadata_for("test")
    table = sa.Table(
        "test_words",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("word", sa.Text),
    )
    metadata.create_all(database.engine)
    db.use(database)
    try:
        with db.session() as session:
            session.execute(db.insert(table), [{"id": 1, "word": "one"}])
            session.execute(db.insert(table).on_conflict_do_nothing(), [{"id": 1, "word": "two"}])
            assert session.scalars(sa.select(table.c.word)).all() == ["one"]
            new = db.insert(table).values(id=1, word="three")
            change = {"word": new.excluded.word}
            session.execute(new.on_conflict_do_update(index_elements=["id"], set_=change))
            assert session.scalars(sa.select(table.c.word)).all() == ["three"]
    finally:
        db.use(None)


def test_many_rows_go_to_postgres_in_a_few_statements(empty_postgres: str) -> None:
    """The driver sends them one after the other, which made an import four times slower (E02.6)."""
    metadata = metadata_for("test")
    table = sa.Table(
        "test_many",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("n", sa.Text),
    )
    database = Database(sa.make_url(empty_postgres))
    metadata.create_all(database.engine)
    statements = []
    sa.event.listen(
        database.engine, "before_cursor_execute", lambda *given: statements.append(given[2])
    )
    rows = [{"id": n, "n": str(n)} for n in range(5_000)]
    with database.session() as session:
        session.execute(sa.insert(table), rows)
        session.execute(
            postgresql.insert(table).on_conflict_do_nothing(), [*rows, {"id": 5_000, "n": "new"}]
        )
        assert len(statements) < 15
        assert session.scalar(sa.select(sa.func.count()).select_from(table)) == 5_001
    database.close()


ONLY_SQLITE = {"curation", "evaluation", "router"}
"""Their owners know (#10, #16, #19). Take a module out when it is done."""


def test_no_module_works_only_with_sqlite() -> None:
    """A file that asks which database it has, as `curation/rows.py` does, is fine."""
    only_sqlite = r"sqlalchemy\.dialects|strftime\('|func\.(julianday|json_each)"
    found = {
        module.name
        for module in all_modules()
        for file in module.migrations.parent.rglob("*.py")
        if not {"tests", "migrations"} & set(file.parts)
        and re.search(only_sqlite, text := file.read_text(encoding="utf-8"))
        and "postgresql" not in text
    }
    assert found <= ONLY_SQLITE, "use `nx_engine.core.sql`, it works with both"


def test_the_example_module_passes_its_own_tests_on_postgres(empty_postgres: str) -> None:
    """The same tests as on SQLite. `NX_TEST_DATABASE=postgres` does this for every module."""
    import os

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n", "0", "engine/nx_engine/modules/hello"],
        cwd=Path(__file__).parents[2],
        env={**os.environ, "NX_TEST_DATABASE": "postgres"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout
    assert "skipped" not in result.stdout

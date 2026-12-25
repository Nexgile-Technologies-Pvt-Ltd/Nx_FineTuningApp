"""The report of slow questions to the database, and of missing indexes (E02.6)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.core import db, slow_queries
from nx_engine.core.db import Database, metadata_for
from nx_engine.core.models import Base

METADATA = metadata_for("test")
LONG_NAME = "a_name_that_makes_the_name_of_its_index_too_long"
"""PostgreSQL shortens names after 63 characters."""
ITEMS = sa.Table(
    "test_items",
    METADATA,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("owner", sa.Text),
    sa.Column("number", sa.Integer),
    sa.Index(None, "owner", "number"),
    sa.Index("ix_test_items_lower", sa.func.lower(sa.column("owner"))),
    sa.Column(LONG_NAME, sa.Integer),
    sa.Index(None, "number", LONG_NAME),
)
SECRET = "a word from a document"


@pytest.fixture(params=["sqlite", "postgres"])
def database(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Database]:
    source: Path | sa.URL = tmp_path / "test.db"
    if request.param == "postgres":
        source = sa.make_url(request.getfixturevalue("empty_postgres"))
    made = Database(source)
    METADATA.create_all(made.engine)
    rows = [{"id": n, "owner": f"owner {n % 9}", "number": n} for n in range(1, 12_001)]
    with made.engine.begin() as connection:
        connection.execute(sa.insert(ITEMS), rows)
        connection.execute(sa.text("ANALYZE test_items"))
    made.close()
    made = Database(source)  # which knows nothing of the slow start
    yield made
    made.close()


def ask(database: Database) -> int:
    with database.read_session() as session:
        found = sa.select(sa.func.count()).select_from(ITEMS).where(ITEMS.c.owner == SECRET)
        count = session.scalar(found) or 0
        # The caller goes on in the same transaction.
        return count + (session.scalar(sa.select(sa.func.count()).select_from(ITEMS)) or 0)


def test_a_question_without_its_index_is_found(
    database: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert ask(database) == 12_000
    assert database.slow.list() == []
    monkeypatch.setattr(slow_queries, "SLOW_SECONDS", 0.0)
    ask(database)
    with_index = [it for it in database.slow.list() if "WHERE" in it.statement]
    assert [it.whole_tables for it in with_index] == [()]

    drop_index(database)
    database = Database(database.file or database.engine.url)  # as after an upgrade
    caplog.set_level(logging.WARNING)
    for _ in range(3):
        assert ask(database) == 12_000
    (found,) = [it for it in database.slow.list() if "WHERE" in it.statement]
    assert found.times == 3
    assert found.total_seconds >= found.longest_seconds > 0
    assert [(it.name, it.rows) for it in found.whole_tables] == [("test_items", 12_000)]
    assert "read all of test_items (about 12,000 rows)" in caplog.text
    assert SECRET not in caplog.text + str(database.slow.list())
    database.close()


def drop_index(database: Database) -> None:
    with database.engine.begin() as connection:
        connection.execute(sa.text("DROP INDEX ix_test_items_owner_number"))


def test_an_index_that_is_not_there_is_named(database: Database) -> None:
    def missing() -> list[tuple[str, str, tuple[str, ...]]]:
        found = slow_queries.missing_indexes(database.engine, [METADATA])
        return [(it.table, it.name, it.columns) for it in found]

    assert missing() == []
    drop_index(database)
    assert missing() == [("test_items", "ix_test_items_owner_number", ("owner", "number"))]


def test_the_report_keeps_the_statements_that_took_the_most_time(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(slow_queries, "SLOW_SECONDS", 0.0)
    monkeypatch.setattr(slow_queries, "MOST", 5)
    with database.read_session() as session:
        for number in range(20):
            session.execute(sa.select(sa.literal_column(str(number))))
    assert len(database.slow.list()) == 5


def test_a_statement_that_cannot_be_explained_changes_nothing(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that was slow is saved, and is not done twice."""
    monkeypatch.setattr(slow_queries, "SLOW_SECONDS", 0.0)
    monkeypatch.setattr(slow_queries, "_scans", lambda _: 1 / 0)
    with database.session() as session:
        session.execute(sa.insert(ITEMS).values(id=20_000, owner=SECRET, number=1))
        session.execute(sa.update(ITEMS).values(number=ITEMS.c.number + 1))
    with database.read_session() as session:
        assert session.scalar(sa.select(ITEMS.c.number).where(ITEMS.c.id == 20_000)) == 2


def test_the_screens_can_ask(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    report = client.get("/api/v1/core/storage/slow-queries").json()
    assert report["missing_indexes"] == []
    monkeypatch.setattr(slow_queries, "SLOW_SECONDS", 0.0)
    name = min(str(index.name) for it in Base.metadata.tables.values() for index in it.indexes)
    with db.current().engine.begin() as connection:
        connection.execute(sa.text(f"DROP INDEX {name}"))
    report = client.get("/api/v1/core/storage/slow-queries").json()
    assert [it["name"] for it in report["missing_indexes"]] == [name]
    assert report["slow"]
    assert client.get("/api/v1/core/storage").json()["database_bytes"] != "0"

"""Rows that an earlier version of the app stored stay whole."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from nx_engine.core.db import Database, alembic_config
from nx_engine.core.modules import read_module

NOW = "2026-12-25 11:30:00.000000"


def add_row(connection: sa.Connection) -> None:
    """A stored row with the number 1, and nothing in the columns that this test does not need."""
    table = sa.Table("datasets_row", sa.MetaData(), autoload_with=connection)
    needed = [c.name for c in table.columns if not c.nullable and c.server_default is None]
    values = {name: NOW if name.endswith("_at") else "1" for name in needed}
    names, marks = ", ".join(needed), ", ".join(f":{name}" for name in needed)
    connection.execute(sa.text(f"INSERT INTO datasets_row ({names}) VALUES ({marks})"), values)


def test_a_check_from_before_the_harmful_mark_stays(tmp_path: Path) -> None:
    module = read_module(Path(__file__).resolve().parents[1])
    database = Database(tmp_path / "old.db")
    with database.engine.begin() as connection:
        config = alembic_config(module, connection)
        command.upgrade(config, "datasets_0001")
        add_row(connection)
        connection.exec_driver_sql(
            "INSERT INTO datasets_support (key, rev, result, reason, findings, checked_at) "
            f"VALUES (1, 1, 'failed', 'SAMPLE reason.', '[]', '{NOW}')"
        )
    database.migrate([module])
    with database.session() as session:
        found = session.execute(sa.text("SELECT result, reason, harmful FROM datasets_support"))
        assert [tuple(row) for row in found] == [("failed", "SAMPLE reason.", 0)]
    database.close()


def test_the_database_refuses_a_change_to_a_stored_reason(tmp_path: Path) -> None:
    module = read_module(Path(__file__).resolve().parents[1])
    database = Database(tmp_path / "new.db")
    database.migrate([module])
    insert = "INSERT INTO datasets_preference (rev, prompt_key, reason, harmful) "
    with database.engine.begin() as connection:
        add_row(connection)
        connection.exec_driver_sql(insert + "VALUES (1, x'00', 'SAMPLE reason.', 0)")
        # Someone changes the file of the database by hand.
        with pytest.raises(sa.exc.DBAPIError, match="a stored row never changes"):
            connection.exec_driver_sql("UPDATE datasets_preference SET reason = 'Another one.'")
        config = alembic_config(module, connection)
        connection.exec_driver_sql("DELETE FROM datasets_preference")
        command.downgrade(config, "datasets_0001")
        assert "datasets_preference" not in sa.inspect(connection).get_table_names()
    database.close()


def test_a_passage_from_before_the_last_page_was_kept_stays(tmp_path: Path) -> None:
    module = read_module(Path(__file__).resolve().parents[1])
    database = Database(tmp_path / "old.db")
    names = "fingerprint, chunk_id, chunk_digest, document_id, document_name, document_version, "
    names += "document_digest, folder"
    with database.engine.begin() as connection:
        command.upgrade(alembic_config(module, connection), "datasets_0002")
        connection.exec_driver_sql(
            f"INSERT INTO datasets_passage (key, page, {names}) "
            "VALUES (1, 4, 'a', 'b', 'c', 'd', 'SAMPLE.pdf', '1', 'e', '/')"
        )
    database.migrate([module])
    with database.session() as session:
        found = session.execute(sa.text("SELECT page, last_page FROM datasets_passage"))
        assert [tuple(row) for row in found] == [(4, None)]
        tables = set(sa.inspect(session.connection()).get_table_names())
    assert {"datasets_mix", "datasets_made_up_in_test", "datasets_search"} <= tables
    with database.engine.begin() as connection:
        command.downgrade(alembic_config(module, connection), "datasets_0002")
        assert "datasets_mix" not in sa.inspect(connection).get_table_names()
    database.close()

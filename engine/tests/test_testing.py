"""The shortcuts that the tests themselves take."""

from __future__ import annotations

import re
import socket
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Barrier

import pytest
import sqlalchemy as sa
from nx_engine.core import db
from nx_engine.core.api import create_app
from nx_engine.core.modules import CORE, enabled_modules
from nx_engine.core.settings import Settings


def _made(database: db.Database) -> dict[str, list[str]]:
    """All tables, indexes and triggers of a SQLite file, with the words of the statement that made each one.

    Alembic does not always write the rules of a table that it makes anew in the same order.
    """
    with database.engine.connect() as connection:
        found = connection.execute(sa.text("SELECT name, sql FROM sqlite_master"))
        return {name: sorted(re.findall(r"\w+", sql or "")) for name, sql in found}


def _rows(database: db.Database, table: str) -> int:
    with database.engine.connect() as connection:
        return connection.scalar(sa.text(f'SELECT count(*) FROM "{table}"')) or 0


def _try_triggers(database: db.Database, names: list[str], together: Barrier) -> None:
    with database.engine.connect() as connection:
        together.wait(10)
        for name in names:
            # Looks for the trigger and changes nothing.
            connection.exec_driver_sql(f"EXPLAIN DROP TRIGGER {name}")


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
        # Each connection knows the copied triggers, which it would not in the one that made the copy.
        triggers = [name for name, words in _made(migrated).items() if "TRIGGER" in words]
        assert triggers
        with ThreadPoolExecutor(4) as pool:
            together = Barrier(4)
            for _ in pool.map(lambda _: _try_triggers(workspace, triggers, together), range(4)):
                pass
        # What the migrations themselves wrote is there too, and not only the tables.
        filled = [it for it in _made(migrated) if it.startswith("alembic_version")]
        assert filled
        assert all(_rows(workspace, it) == _rows(migrated, it) == 1 for it in filled)
    finally:
        migrated.close()


def test_a_small_server_opens_without_looking_for_its_own_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow(_name: str = "") -> str:
        raise AssertionError("on a Mac this can take 35 seconds")

    monkeypatch.setattr(socket, "getfqdn", slow)
    with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        assert (server.server_name, server.server_port) == ("localhost", server.server_address[1])


def test_apps_share_the_description_of_the_same_routes_and_of_no_others(settings: Settings) -> None:
    first, second = create_app(settings), create_app(settings)
    paths = first.openapi()["paths"]
    second.openapi()["paths"].clear()  # its own copy
    assert first.openapi()["paths"] is paths and len(paths) > 100
    third = create_app(settings)

    @third.get("/api/v1/one-more", openapi_extra={"x-right": "look"})
    def one_more() -> None: ...

    assert {*third.openapi()["paths"]} - {*paths} == {"/api/v1/one-more"}

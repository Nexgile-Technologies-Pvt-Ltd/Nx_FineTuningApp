"""Finds the questions to the database that take too long, and the indexes that are missing (NFR-8, E02.6).

Each engine keeps its slowest statements since its start, without the values in them, because a value can come from a
document. For a statement that was slow, the database says which large tables it read from the first row to the last.
That is how a missing index shows. The second way is a comparison of the indexes that the code of the modules names
with those that are there.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from .types import utc_now

log = logging.getLogger(__name__)

SLOW_SECONDS = 0.5
"""What one statement may take (proposed). A list opens in 2 seconds and asks more than one question."""
MOST = 100
"""How many different statements are kept (proposed)."""
LARGE_ROWS = 10_000
"""A table with fewer rows may be read as a whole (proposed)."""
LONGEST_TEXT = 4_000

_BEGAN = "nx_began"
_IN_SQLITE = "SELECT name FROM sqlite_master WHERE type = 'index'"
_IN_POSTGRES = "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()"
_PLANNED = re.compile(r"\s*(SELECT|WITH|UPDATE|DELETE|INSERT)\b", re.IGNORECASE)
_SCANNED = re.compile(r"SCAN (\w+)\b(?! USING)")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class WholeTable:
    """A table that a statement read from the first row to the last."""

    name: str
    rows: int
    """As the database estimates it."""


@dataclass(frozen=True, slots=True)
class SlowQuery:
    """A statement that took longer than `SLOW_SECONDS`, without its values."""

    statement: str
    times: int
    total_seconds: float
    longest_seconds: float
    last_at: datetime
    whole_tables: tuple[WholeTable, ...]
    """Empty when an index was used everywhere, or when the database could not say."""


@dataclass(frozen=True, slots=True)
class MissingIndex:
    """An index that the code names and the database does not have."""

    table: str
    name: str
    columns: tuple[str, ...]


class SlowQueries:
    """Watches one database."""

    def __init__(self, engine: sa.Engine) -> None:
        self.since = utc_now()
        self._found: dict[str, SlowQuery] = {}
        self._lock = threading.Lock()
        sa.event.listen(engine, "before_cursor_execute", self._before)
        sa.event.listen(engine, "after_cursor_execute", self._after)

    def list(self) -> list[SlowQuery]:
        """The statements that took the most time together come first."""
        with self._lock:
            return sorted(self._found.values(), key=lambda it: -it.total_seconds)

    def _before(self, connection: sa.Connection, *_: object) -> None:
        connection.info[_BEGAN] = time.perf_counter()

    def _after(
        self,
        connection: sa.Connection,
        _cursor: object,
        statement: str,
        parameters: Any,
        _context: object,
        is_many: bool,
    ) -> None:
        seconds = time.perf_counter() - connection.info.pop(_BEGAN, time.perf_counter())
        if seconds < SLOW_SECONDS:
            return
        text = _SPACE.sub(" ", statement).strip()[:LONGEST_TEXT]
        with self._lock:
            known = self._found.get(text)
        tables = known.whole_tables if known else ()
        # A table grows, so the slowest time so far is the one to explain.
        is_slowest = known is None or seconds > known.longest_seconds
        if is_slowest and not is_many and _PLANNED.match(statement):
            tables = tuple(_whole_tables(connection, statement, parameters))
        with self._lock:
            known = self._found.get(text) or SlowQuery(text, 0, 0.0, 0.0, utc_now(), tables)
            self._found[text] = replace(
                known,
                times=known.times + 1,
                total_seconds=known.total_seconds + seconds,
                longest_seconds=max(known.longest_seconds, seconds),
                last_at=utc_now(),
                whole_tables=tables,
            )
            if len(self._found) > MOST:
                del self._found[min(self._found, key=lambda it: self._found[it].total_seconds)]
        whole = ", ".join(f"{it.name} (about {it.rows:,} rows)" for it in tables)
        log.warning(
            "a question to the database took %.1f s%s: %s",
            seconds,
            f" and read all of {whole}" if whole else "",
            text[:500],
        )


def _whole_tables(
    connection: sa.Connection, statement: str, parameters: Any
) -> Iterator[WholeTable]:
    """Ask the database how it reads the tables. This does not run the statement again."""
    raw = connection.connection.cursor()
    is_sqlite = connection.dialect.name == "sqlite"
    try:
        if is_sqlite:
            raw.execute(f"EXPLAIN QUERY PLAN {statement}", parameters)
            names = {found[1] for row in raw.fetchall() if (found := _SCANNED.match(row[3]))}
            for name in sorted(names):
                if rows := _rows_in_sqlite(raw, name):
                    yield WholeTable(name, rows)
            return
        # A savepoint, so that a statement which cannot be explained does not end the work of the caller.
        raw.execute("SAVEPOINT nx_slow")
        try:
            raw.execute(f"EXPLAIN (FORMAT JSON) {statement}", parameters)
            plan = raw.fetchall()[0][0]
        finally:
            raw.execute("ROLLBACK TO SAVEPOINT nx_slow")
            raw.execute("RELEASE SAVEPOINT nx_slow")
        scanned = set(_scans((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]))
        for name in sorted(scanned):
            raw.execute("SELECT reltuples FROM pg_class WHERE oid = to_regclass(%s)", (name,))
            rows = int((raw.fetchone() or (0,))[0] or 0)
            if rows >= LARGE_ROWS:
                yield WholeTable(name, rows)
    except Exception as error:
        log.info("the database did not say how it reads a slow statement: %s", error)
    finally:
        raw.close()


def _rows_in_sqlite(cursor: Any, table: str) -> int:
    """SQLite keeps no estimate. The largest row number is one, and it is found at once."""
    cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,))
    if cursor.fetchone() is None:  # An alias or a part of the statement.
        return 0
    try:
        cursor.execute(f'SELECT max(rowid) FROM "{table}"')  # noqa: S608 - a name from `sqlite_master`
    except Exception:
        cursor.execute(f'SELECT count(*) FROM "{table}"')  # noqa: S608
    rows = int((cursor.fetchone() or (0,))[0] or 0)
    return rows if rows >= LARGE_ROWS else 0


def _scans(node: dict[str, Any]) -> Iterator[str]:
    if node.get("Node Type") == "Seq Scan":
        yield str(node["Relation Name"])
    for inner in node.get("Plans", ()):
        yield from _scans(inner)


def missing_indexes(engine: sa.Engine, models: Iterable[sa.MetaData]) -> list[MissingIndex]:
    """Compare what the code names with what is there. A table that is not there belongs to a module that is off."""
    missing = []
    with engine.connect() as connection:
        is_sqlite = connection.dialect.name == "sqlite"
        tables = set(sa.inspect(connection).get_table_names())
        names = set(connection.scalars(sa.text(_IN_SQLITE if is_sqlite else _IN_POSTGRES)))
        prepared = connection.dialect.identifier_preparer
    for metadata in models:
        for table in metadata.tables.values():
            for index in sorted(table.indexes, key=lambda it: str(it.name)):
                # PostgreSQL shortens a long name, and SQLAlchemy knows how.
                name = str(prepared.format_index(index)).strip('"')
                if table.name in tables and name not in names:
                    columns = tuple(column.name for column in index.columns)
                    missing.append(MissingIndex(table.name, name, columns))
    return missing

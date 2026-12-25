"""One made-up row in every table that belongs to a project."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

import sqlalchemy as sa

from nx_engine.core.ids import new_id
from nx_engine.core.modules import all_modules
from nx_engine.modules.security.identity.separation import tables_of
from nx_engine.modules.security.identity.tables import rules
from nx_engine.modules.security.tests.team_server import PAYMENTS

TABLES = tables_of(all_modules())
RULES = {it.table: it for it in rules(TABLES)}
SEPARATED = sorted(name for name, rule in RULES.items() if rule.shared is None)
THEIRS = {*SEPARATED, "datasets_passage"}
"""Whose content no route shows. Passages have no rule, but are found only through a row."""
MARK = "belongs-to-payments"
REAL = {
    ("api_tuning_files", "ends_at"): datetime(2100, 1, 1, tzinfo=UTC),
    ("registry_keys", "state"): "trusted",
    ("traces_trace", "keep_until"): datetime(2100, 1, 1, tzinfo=UTC),
}
"""Where a made-up text would stop a route before it shows anything, or where a module tidies up a row whose
time is over while a test still looks at it."""


class Filler:
    """Writes one row into every table that belongs to the project PAYMENTS."""

    def __init__(self, reach: str = PAYMENTS) -> None:
        self.rows: dict[str, dict[str, Any]] = {"projects_projects": {"id": reach}}
        self.project = reach

    def value(self, table: str, column: str) -> Any:
        """What another row has to say to belong to the row of this table."""
        return self.row(table)[column]

    def row(self, name: str) -> dict[str, Any]:
        done = self.rows.get(name)
        if done is not None and len(done) > 1:
            return done
        table, rule = TABLES[name], RULES[name]
        row = self.rows.setdefault(name, {})
        for column in table.columns:
            if column.name in row:
                continue
            row[column.name] = REAL.get((name, column.name)) or self._made_up(name, column)
        for column in table.columns:
            for key in column.foreign_keys:
                parent = key.column.table.name
                row[column.name] = None if parent == name else self.value(parent, key.column.name)
        if rule.ways:
            way = rule.ways[0]
            row[way.column] = self.value(way.table, str(way.key)) if way.table else self.project
            if way.kind:
                row[way.kind] = way.value
        return row

    def _made_up(self, table: str, column: sa.Column[Any]) -> Any:
        kind = column.type
        mark = MARK if table in THEIRS else "for-everybody"
        if column.name == "project_id":
            return self.project
        if isinstance(kind, sa.String):
            length = kind.length or 1000
            if column.name.endswith("_id") or column.name == "id" or length == 36:
                return new_id()
            return (mark + column.name)[:length]
        if isinstance(kind, sa.Boolean):
            return False
        if isinstance(kind, sa.Integer):
            return 77
        if isinstance(kind, sa.Numeric | sa.Float):
            return 7
        if isinstance(kind, sa.LargeBinary):
            return b"payments"
        if isinstance(kind, sa.JSON):
            return {"note": mark}
        if isinstance(kind, sa.Date):
            return date(2026, 12, 1)
        return datetime(2026, 12, 1, tzinfo=UTC)

    def write(self, connection: sa.Connection) -> None:
        for name in SEPARATED:
            self.row(name)
        written: set[str] = set()

        def add(name: str) -> None:
            if name in written:
                return
            written.add(name)
            for column in TABLES[name].columns:
                for key in column.foreign_keys:
                    add(key.column.table.name)
            connection.execute(sa.insert(TABLES[name]).values(**self.rows[name]))

        for name in list(self.rows):
            _without_triggers(connection, name)
            add(name)


def _without_triggers(connection: sa.Connection, table: str) -> None:
    """Some modules refuse changes with a trigger, for example in a frozen dataset."""
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"ALTER TABLE {table} DISABLE TRIGGER USER")
        return
    found = sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :table")
    for trigger in connection.scalars(found, {"table": table}).all():
        connection.exec_driver_sql(f'DROP TRIGGER "{trigger}"')


def ids_of(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """The ID of the other project's object for each name in the path of a route."""
    found: dict[str, str] = {}
    for table, row in rows.items():
        name = table.partition("_")[2].removesuffix("s")
        for column in ("id", f"{name}_id"):
            if isinstance(row.get(column), str):
                found.setdefault(f"{name}_id", row[column])
    return found

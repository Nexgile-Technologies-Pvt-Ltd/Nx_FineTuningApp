"""Which changes of the database the version before can live with (E02.5).

On a team server the old version goes on while the database is upgraded, and `helm rollback` brings it back without a
backup. Both work when a step of a migration only adds things: a table, a column that may be empty or has a default, or
an index. This module watches what each step really tells PostgreSQL, and the database remembers it. An older version
then opens the newer database, or says that it cannot.

A step that takes something away needs two releases: the first one no longer uses it, and the next one removes it.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa

from .models import StepRow

_NAME = r'"?(\w+)"?'
_NEW_TABLE = re.compile(rf"CREATE TABLE (?:IF NOT EXISTS )?{_NAME}", re.I)
_NEW_COLUMN = re.compile(rf"ALTER TABLE {_NAME} ADD COLUMN {_NAME} (.*)", re.I)
_ON_A_TABLE = re.compile(
    # It reads statements, and makes none.
    r"(?:ALTER TABLE (?:ONLY )?|CREATE UNIQUE INDEX \S+ ON |CREATE TRIGGER .*? ON |INSERT INTO |DELETE FROM )"  # noqa: S608
    + _NAME,
    re.I,
)
_FILLS = re.compile("UPDATE " + _NAME + " SET (.*?)(?: FROM | WHERE |$)", re.I)  # noqa: S608
_LEADS = re.compile(rf"ALTER TABLE {_NAME} ADD CONSTRAINT \S+ FOREIGN KEY ?\((.*?)\)", re.I)
_HARMLESS = re.compile(
    r"(CREATE INDEX|DROP INDEX|SELECT|COMMENT ON|CREATE (OR REPLACE )?FUNCTION)\b", re.I
)
_OF_ALEMBIC = re.compile(r'(INSERT INTO|UPDATE|DELETE FROM|CREATE TABLE) "?alembic_version_', re.I)


@dataclass(slots=True)
class Step:
    """What one step of a migration did."""

    module: str
    revision: str
    breaks: str = ""
    """The first statement that the version before may not live with. Empty: it can go on."""


@dataclass(slots=True)
class _Watch:
    done: list[Step] = field(default_factory=list)
    _tables: set[str] = field(default_factory=set)
    _columns: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    _breaks: str = ""

    def statement(self, text: str) -> None:
        text = " ".join(text.split())
        if not self._breaks and not self._only_adds(text):
            self._breaks = text[:300]

    def _only_adds(self, text: str) -> bool:
        if _HARMLESS.match(text) or _OF_ALEMBIC.match(text):
            return True
        if new := _NEW_TABLE.match(text):
            self._tables.add(new[1])
            return True
        if added := _NEW_COLUMN.match(text):
            table, column, kind = added.groups()
            self._columns[table].add(column)
            # The version before does not know the column, so it never gives it a value.
            return (
                table in self._tables or "NOT NULL" not in kind.upper() or "DEFAULT" in kind.upper()
            )
        if fills := _FILLS.match(text):
            columns = set(re.findall(rf"(?:^|, ?){_NAME} ?=", fills[2]))
            return fills[1] in self._tables or columns <= self._columns[fills[1]]
        if leads := _LEADS.match(text):
            columns = {name.strip(' "') for name in leads[2].split(",")}
            if columns <= self._columns[leads[1]]:
                return True  # Empty, as long as the version before writes the row.
        on = _ON_A_TABLE.match(text)
        return bool(on and on[1] in self._tables)

    def end(self, module: str, revision: str) -> None:
        self.done.append(Step(module, revision, self._breaks))
        self._tables, self._breaks = set(), ""
        self._columns.clear()


@contextmanager
def watched(connection: sa.Connection) -> Iterator[tuple[list[Step], Callable[[str, str], None]]]:
    """Watch the steps in this block. Gives the list of them, and what Alembic calls after each."""
    watch = _Watch()

    def heard(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        watch.statement(statement)

    sa.event.listen(connection, "before_cursor_execute", heard)
    try:
        yield watch.done, watch.end
    finally:
        sa.event.remove(connection, "before_cursor_execute", heard)


def remember(steps: list[Step], connection: sa.Connection) -> None:
    """Note what these steps did, for a version that does not know them."""
    if steps:
        rows = [{"revision": s.revision, "module": s.module, "breaks": s.breaks} for s in steps]
        connection.execute(sa.insert(StepRow), rows)


def that_break(
    versions: Mapping[str, set[str]], known: Mapping[str, set[str]], connection: sa.Connection
) -> dict[str, str]:
    """For each module that is newer than we know: why we cannot use its tables, or an empty text when we can.

    `versions` has the revisions of the database by module, `known` has ours.
    """
    newer = [name for name, found in versions.items() if not found <= known.get(name, set())]
    if not newer:
        return {}
    steps: dict[str, dict[str, str]] = {name: {} for name in newer}
    if sa.inspect(connection).has_table(StepRow.__tablename__):
        for row in connection.execute(sa.select(StepRow.module, StepRow.revision, StepRow.breaks)):
            if row.module in steps and row.revision not in known.get(row.module, set()):
                steps[row.module][row.revision] = row.breaks
    return {
        name: next((why for why in steps[name].values() if why), "")
        if versions[name] - known.get(name, set()) <= steps[name].keys()
        else "a newer version did not say what it changed"
        for name in newer
    }

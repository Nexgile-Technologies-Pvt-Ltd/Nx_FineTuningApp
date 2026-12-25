"""Backups of a team server: the database and the files, as they were at one moment (E02.3, NFR-9).

    make(server, place)        copies everything into the place for backups

`backup_watch.py` does that when it is time, and says when something is wrong. `restore.py` brings a backup back.
How the copies are stored is in `backup_place.py`.

The two halves fit together without stopping anybody. The database gives one snapshot, in which no later change
is visible. A file never changes, because its digest is its name, and a file that nothing uses any more stays for
another 7 days. So the files that the snapshot names can be copied afterwards.
"""

from __future__ import annotations

import hashlib
import json
import logging
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Final

from .. import __version__
from . import artifacts
from .backup_place import Conveyor, Head, Place
from .db import VERSION_TABLE
from .errors import AppError, NotAvailableError, StorageError
from .ids import new_id
from .server import connector, explained
from .settings import ServerSettings
from .types import utc_now

log = logging.getLogger(__name__)

RESTORE_WITHIN = timedelta(hours=4)
LOSE_AT_MOST = timedelta(hours=1)
"""The targets of NFR-9 (proposed)."""
BACKUP, TEST = "core.backup", "core.backup_test"
"""The jobs. See `backup_watch.py`."""

FORMAT = 2
ROWS_PIECE = 4 * 1024 * 1024
FILE_PIECE = 8 * 1024 * 1024
LIST_PIECE = 256 * 1024
"""How large the pieces are, for rows on average (proposed)."""

type Progress = Callable[[int, int | None, str], object]


def silent(_done: int, _total: int | None, _note: str) -> None:
    """Say nothing about the progress."""


def _short(name: str) -> str:
    return f"{artifacts.read_name(name)[0][:12]}…"


class BackupIncompleteError(StorageError):
    """The backup exists, but some files are not in it."""

    code = "core.backup_incomplete"
    title = "The backup is not complete"

    def __init__(self, missing: Sequence[dict[str, str]]) -> None:
        names = ", ".join(f"{_short(file['name'])} ({file['reason']})" for file in missing[:5])
        more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
        super().__init__(
            f"The database names {len(missing)} files that could not be copied: {names}{more}.",
            next_step="The next backup tries again. If it stays, look at the problems of the stored files.",
        )


# --- Reading the database -------------------------------------------------------------------------------------

# The same rows give the same text on every server, whatever its own settings are.
PLAIN_TEXT = (
    "SET TIME ZONE 'UTC'",
    "SET datestyle TO 'ISO, YMD'",
    "SET intervalstyle TO 'postgres'",
    "SET bytea_output TO 'hex'",
    "SET extra_float_digits TO 1",
    "SET client_encoding TO 'UTF8'",
)


class RowsHiddenError(StorageError):
    """The database would leave out rows without a word."""

    code = "core.backup_rows_hidden"
    title = "The database hides rows from the backup"

    def __init__(self, names: Sequence[str]) -> None:
        super().__init__(
            f"These tables have rules for their rows that this app did not make: {', '.join(names)}.",
            next_step="Remove these rules (`DROP POLICY`), then start a backup.",
        )


PROJECTS: Final = "nx.projects"
"""A transaction names here the projects that it may see, and `*` stands for all of them. The rules that `security`
puts into the database read it (docs/decisions/E20.7.md)."""


def _nothing_is_hidden(cursor: Any) -> None:
    """Refuse rules that could leave out rows. PostgreSQL would not say that it left out some."""
    cursor.execute(
        "SELECT c.relname FROM pg_class c WHERE c.relnamespace = current_schema()::regnamespace "
        "AND row_security_active(c.oid) AND (SELECT count(*) = 0 OR bool_or("
        "    p.polqual IS NULL OR NOT p.polpermissive "
        "    OR position(%s IN pg_get_expr(p.polqual, p.polrelid)) = 0) "
        "  FROM pg_policy p WHERE p.polrelid = c.oid AND p.polcmd IN ('r', '*')) ORDER BY 1",
        (f"current_setting('{PROJECTS}'::text, true)",),
    )
    if names := [name for (name,) in cursor.fetchall()]:
        raise RowsHiddenError(names)


@contextmanager
def snapshot(server: ServerSettings) -> Iterator[Any]:
    """Return a cursor that sees the database as it is now, however long that takes, and can change nothing."""
    with explained():
        connection = connector(server)()
        try:
            connection.autocommit = True
            cursor = connection.cursor()
            for statement in PLAIN_TEXT:
                cursor.execute(statement)
            cursor.execute("BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            # The first question makes the snapshot. It also asks for the rows of all projects.
            cursor.execute(f"SELECT set_config('{PROJECTS}', '*', true)")
            _nothing_is_hidden(cursor)
            yield cursor
        finally:
            connection.close()


@dataclass(frozen=True, slots=True)
class Table:
    """What has to be known about a table to copy it."""

    name: str
    columns: tuple[str, ...]
    order: tuple[str, ...]
    """The primary key, so that an unchanged part of the table gives the same pieces."""

    def rows(self) -> str:
        columns = ", ".join(map(quoted, self.columns))
        order = f" ORDER BY {', '.join(map(quoted, self.order))}" if self.order else ""
        return f"COPY (SELECT {columns} FROM {quoted(self.name)}{order}) TO STDOUT"  # noqa: S608


def quoted(name: str) -> str:
    """Return a name for SQL."""
    return '"' + name.replace('"', '""') + '"'


def tables(cursor: Any) -> list[Table]:
    """Return every table except those in which Alembic counts versions."""
    cursor.execute(
        "SELECT c.relname, "
        "  array(SELECT a.attname::text FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attnum > 0 "
        "        AND NOT a.attisdropped AND a.attgenerated = '' ORDER BY a.attnum), "
        "  array(SELECT a.attname::text FROM pg_index i "
        "        CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(number, place) "
        "        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.number "
        "        WHERE i.indrelid = c.oid AND i.indisprimary ORDER BY k.place) "
        "FROM pg_class c WHERE c.relkind = 'r' AND c.relnamespace = current_schema()::regnamespace "
        "ORDER BY c.relname"
    )
    found = [
        Table(name, tuple(columns), tuple(order)) for name, columns, order in cursor.fetchall()
    ]
    return [table for table in found if not table.name.startswith(VERSION_TABLE)]


def revisions(cursor: Any) -> dict[str, list[str]]:
    """Return the version of the tables, by module."""
    cursor.execute(
        "SELECT tablename::text FROM pg_tables WHERE schemaname = current_schema() ORDER BY 1"
    )
    names = [name for (name,) in cursor.fetchall() if name.startswith(VERSION_TABLE)]
    found = {}
    for name in names:
        cursor.execute(f"SELECT version_num FROM {quoted(name)} ORDER BY 1")  # noqa: S608
        found[name.removeprefix(VERSION_TABLE)] = [number for (number,) in cursor.fetchall()]
    return found


def sequences(cursor: Any) -> dict[str, int]:
    """Return the last number of each counter that was used."""
    cursor.execute(
        "SELECT sequencename::text, last_value FROM pg_sequences "
        "WHERE schemaname = current_schema() AND last_value IS NOT NULL"
    )
    return dict(cursor.fetchall())


class Digest:
    """A digest of rows that does not depend on their order, because databases sort text in different ways."""

    def __init__(self) -> None:
        self.rows = 0
        self._sum = 0

    def add(self, row: bytes) -> None:
        self.rows += 1
        self._sum += int.from_bytes(hashlib.blake2b(row, digest_size=16).digest())

    def write(self, row: bytes) -> None:
        """`COPY` writes one row at a time:
        https://www.postgresql.org/docs/current/protocol-message-formats.html"""
        self.add(row)

    def text(self) -> str:
        return f"{self._sum % (1 << 128):032x}"


class Rows(Digest):
    """Cuts rows into pieces. Where it cuts depends on the rows alone, so a new row changes one piece only."""

    def __init__(self, store: Callable[[bytes], Future[str]], size: int = ROWS_PIECE) -> None:
        super().__init__()
        self._store = store
        self._smallest, self._largest = size // 4, 2 * size
        # A row ends a piece with a chance that fits its length.
        self._chance = (1 << 32) / (size - self._smallest)
        self._waiting: list[bytes] = []
        self._size = 0
        self._pieces: list[Future[str]] = []
        self.size = 0

    def write(self, row: bytes) -> None:
        self.add(row)
        self._waiting.append(row)
        self._size += len(row)
        if self._size >= self._smallest and (
            zlib.crc32(row) < len(row) * self._chance or self._size >= self._largest
        ):
            self._cut()

    def _cut(self) -> None:
        if self._waiting:
            self._pieces.append(self._store(b"".join(self._waiting)))
            self.size += self._size
            self._waiting, self._size = [], 0

    def finish(self) -> list[str]:
        """Return the names of the pieces, in order."""
        self._cut()
        return [piece.result() for piece in self._pieces]


# --- Making a backup --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Made:
    """A backup that is in its place."""

    head: Head
    missing: tuple[dict[str, str], ...]
    """Files that the database names, and that could not be copied."""
    written: int
    """Pieces that were not there yet."""


def make(
    server: ServerSettings,
    place: Place,
    *,
    progress: Progress = silent,
    distrust: Iterable[str] = (),
) -> Made:
    """Copy the database and the files into the place. `distrust` names pieces that a test found damaged."""
    before = len(place.known())
    place.distrust(distrust)
    place.mine.clear()
    began = utc_now()
    with Conveyor() as conveyor:

        def store(piece: bytes) -> Future[str]:
            return conveyor.add(place.put, piece)

        with snapshot(server) as cursor:
            copied = []
            found = tables(cursor)
            for number, table in enumerate(found):
                progress(number, len(found), "Copying the database")
                rows = Rows(store)
                cursor.execute(table.rows(), stream=rows)
                copied.append(
                    {
                        "name": table.name,
                        "columns": table.columns,
                        "rows": rows.rows,
                        "digest": rows.text(),
                        "size": rows.size,
                        "pieces": rows.finish(),
                    }
                )
            versions, counters = revisions(cursor), sequences(cursor)
            cursor.execute(
                "SELECT project_id, digest, size, state, unused_since IS NULL FROM core_files"
                " ORDER BY project_id, digest"
            )
            wanted = [_Wanted(*row) for row in cursor.fetchall()]
        files = _Files(place, conveyor, progress)
        files.copy(wanted)
        listed = Rows(store, LIST_PIECE)
        for line in files.lines():
            listed.write(line)
        pieces = listed.finish()
    index = {
        "format": FORMAT,
        "revisions": versions,
        "tables": copied,
        "sequences": counters,
        "files": {"count": listed.rows, "size": files.size, "pieces": pieces},
        "missing": files.missing,
        "missing_before": files.missing_before,
        "secrets": sorted(server.secrets),
    }
    is_complete = not files.missing
    head = Head(
        id=new_id(),
        key_id=place.key.id,
        snapshot_at=began,
        finished_at=utc_now(),
        expires_at=_expires(server, place, began, is_complete=is_complete),
        installation=server.installation,
        app_version=__version__,
        is_complete=is_complete,
        rows=sum(int(table["rows"]) for table in copied),  # type: ignore[call-overload]
        files=listed.rows,
        size=sum(int(table["size"]) for table in copied) + files.size,  # type: ignore[call-overload]
    )
    place.save(head, index)
    return Made(head, tuple(files.missing), len(place.known()) - before)


def _expires(
    server: ServerSettings, place: Place, began: datetime, *, is_complete: bool
) -> datetime:
    """The first complete backup of a day stays longer than the others."""
    settings = server.backup
    assert settings
    days = {
        head.snapshot_at.date()
        for head in place.heads()
        if head.is_complete
        and head.expires_at - head.snapshot_at >= timedelta(days=settings.keep_days)
    }
    if is_complete and began.date() not in days:
        return began + timedelta(days=settings.keep_days)
    return began + timedelta(hours=settings.keep_hours)


@dataclass(frozen=True, slots=True)
class _Wanted:
    project_id: str
    digest: str
    size: int
    state: str
    is_used: bool

    @property
    def name(self) -> str:
        return artifacts.name_of(self.digest, self.project_id)


@dataclass
class _Files:
    """Copies the files that a snapshot names."""

    place: Place
    conveyor: Conveyor
    progress: Progress
    size: int = 0
    missing: list[dict[str, str]] = field(default_factory=list)
    missing_before: list[str] = field(default_factory=list)
    """The app knew already that these were gone or changed. No backup can bring them back."""
    _copied: dict[str, tuple[int, list[str]]] = field(default_factory=dict)

    def copy(self, wanted: Sequence[_Wanted]) -> None:
        there = self._there_already({file.name for file in wanted})
        total = sum(file.size for file in wanted)
        waiting: list[tuple[_Wanted, Future[list[str]]]] = []
        for file in wanted:
            self.progress(self.size, total, "Copying the files")
            if file.name in there:
                self._take(file, there[file.name])
            elif file.size <= FILE_PIECE:
                waiting.append((file, self.conveyor.add(self._small, file.name)))
            else:
                self._try(file, partial(self._large, file.name))
        for file, copying in waiting:
            self._try(file, copying.result)

    def _there_already(self, wanted: set[str]) -> dict[str, list[str]]:
        """Return the pieces of the files that the latest backup holds, so that no file is read twice."""
        latest = next(
            (head for head in self.place.heads() if head.key_id == self.place.key.id), None
        )
        if latest is None:
            return {}
        known, found = self.place.known(), {}
        try:
            names = self.place.index(latest)["files"]["pieces"]
            for piece in self.conveyor.in_order(self.place.get, names):
                for line in piece.splitlines():
                    file = json.loads(line)
                    name = file.get("name") or file["digest"]  # as in the first format
                    if name in wanted and known.issuperset(file["pieces"]):
                        found[name] = file["pieces"]
        except AppError as error:
            log.warning("The latest backup cannot be read, so all is copied: %s", error.detail)
        return found

    def _try(self, file: _Wanted, copy: Callable[[], list[str]]) -> None:
        try:
            self._take(file, copy())
        except _NotCopiedError as error:
            if not file.is_used:
                return  # Nothing needs it, and a clean-up may have removed it.
            if file.state != artifacts.FileState.OK:
                self.missing_before.append(file.name)
            else:
                self.missing.append({"name": file.name, "reason": str(error)})

    def _take(self, file: _Wanted, pieces: list[str]) -> None:
        self.place.keep(pieces)
        self.size += file.size
        self._copied[file.name] = (file.size, pieces)

    def _small(self, name: str) -> list[str]:
        with _reading(name) as file:
            content = file.read()
        if hashlib.sha256(content).hexdigest() != artifacts.read_name(name)[0]:
            raise _NotCopiedError("it was changed")
        return [self.place.put(content)]

    def _large(self, name: str) -> list[str]:
        found = hashlib.sha256()
        pieces = []
        with _reading(name) as file:
            while block := file.read(FILE_PIECE):
                found.update(block)
                pieces.append(self.conveyor.add(self.place.put, block))
        names = [piece.result() for piece in pieces]
        if found.hexdigest() != artifacts.read_name(name)[0]:
            raise _NotCopiedError("it was changed")
        return names

    def lines(self) -> Iterator[bytes]:
        for name, (size, pieces) in sorted(self._copied.items()):
            line = {"name": name, "size": size, "pieces": pieces}
            yield json.dumps(line, separators=(",", ":")).encode() + b"\n"


class _NotCopiedError(Exception):
    """A file of the workspace cannot be read. The text says why."""


@contextmanager
def _reading(name: str) -> Iterator[Any]:
    digest, project_id = artifacts.read_name(name)
    try:
        with artifacts.open(digest, project_id=project_id) as file:
            yield file
    except artifacts.FileMissingError:
        raise _NotCopiedError("it is gone") from None
    except NotAvailableError:
        raise
    except AppError as error:  # the encryption refuses it
        raise _NotCopiedError("it was changed") from error

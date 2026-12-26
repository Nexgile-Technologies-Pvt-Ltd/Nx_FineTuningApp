"""Brings a backup of a team server back, and tries that out once a month (E02.3).

    restore(settings, modules, "latest")    into an empty installation, before the server starts for the first time
    try_out(server, place, head)            does the same beside the real data, and takes all of it back

Both make the tables with the migrations of the time of the backup, fill them, and read every row back from the
database. So "all digests match" is said about what the database really holds.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from . import artifacts, db, disks
from .backup import (
    BACKUP,
    FORMAT,
    LOSE_AT_MOST,
    PLAIN_TEXT,
    RESTORE_WITHIN,
    TEST,
    Digest,
    Progress,
    Table,
    quoted,
    silent,
    tables,
)
from .backup_place import BackupDamagedError, Conveyor, Head, Place
from .errors import ConflictError, NotAvailableError, StorageError
from .ids import new_id
from .models import JobRow, ServerRow
from .modules import ModuleInfo
from .server import MIGRATION_LOCK, connector, explained, open_database, storage_of
from .settings import ServerSettings, Settings
from .types import utc_now

SCRATCH = "nx_restore_test"


class DatabaseNotEmptyError(ConflictError):
    """A restore never touches a database that holds something."""

    code = "core.database_not_empty"
    title = "This database is not empty"

    def __init__(self) -> None:
        super().__init__(
            "A backup can only be restored into an empty installation, and this database has tables already. "
            "Nothing was changed.",
            next_step="Make a new, empty database and name it in the Helm chart. To go on with this one, take "
            "`restore.backup` out of the values.",
        )


class NoRoomToTryError(NotAvailableError):
    """The database user may not make a schema, so no backup can be tried out."""

    code = "core.no_test_schema"
    title = "The backup could not be tried out"

    def __init__(self, database: str, user: str) -> None:
        super().__init__(
            f"To try out a backup, the user {user} has to be allowed to make a schema in the database {database}.",
            next_step=f"Let the owner of the database run: GRANT CREATE ON DATABASE {quoted(database)} "
            f"TO {quoted(user)}",
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Report:
    """What a restore brought back, or what a test found."""

    backup_id: str
    installation: str
    """Where the backup was made."""
    snapshot_at: str
    is_complete: bool
    rows_by_part: dict[str, int]
    files: int
    size: int
    missing: list[dict[str, str]]
    """Files that were not in the backup."""
    secrets: list[str]
    """Names of secrets that the old installation had, and this one has not."""
    seconds: float
    lost_seconds: float | None = None
    """How old the data was when the server stopped. Only a real restore knows."""

    @property
    def rows(self) -> int:
        return sum(self.rows_by_part.values())

    @property
    def is_in_time(self) -> bool:
        return self.seconds <= RESTORE_WITHIN.total_seconds()

    def as_json(self) -> dict[str, Any]:
        return asdict(self)

    def text(self) -> str:
        """Return the report for the log."""
        lines = [
            f"Restored the backup {self.backup_id} of “{self.installation}”, made at {self.snapshot_at}.",
            "",
            *(f"  {part:<14}{rows:>12,} rows" for part, rows in self.rows_by_part.items()),
            f"  {'files':<14}{self.files:>12,} files, {disks.size_text(self.size)}",
            "",
            "All rows and files have the digests that were written down when the backup was made.",
        ]
        if self.missing:
            lines += ["", f"NOT COMPLETE. These {len(self.missing)} files were not in the backup:"]
            lines += [f"  {file['name']}: {file['reason']}" for file in self.missing]
        if self.secrets:
            lines += [
                "",
                f"The old installation also had these secrets: {', '.join(self.secrets)}.",
            ]
        lines += ["", _compared("Time to restore", self.seconds, RESTORE_WITHIN)]
        if self.lost_seconds is not None:
            lines.append(_compared("Data lost", self.lost_seconds, LOSE_AT_MOST))
        return "\n".join(lines)


def _compared(what: str, seconds: float, target: timedelta) -> str:
    verdict = "met" if seconds <= target.total_seconds() else "NOT MET"
    hours = target.total_seconds() / 3600
    return f"{what}: {_time(seconds)}. The target of {hours:.0f} h (NFR-9, proposed) is {verdict}."


def _time(seconds: float) -> str:
    hours, rest = divmod(round(seconds), 3600)
    return f"{hours} h {rest // 60} min {rest % 60} s"


@dataclass(frozen=True, slots=True)
class FilesKey:
    """How to encrypt the files as the server did that made the backup. `security` knows that, see `restored_files.py`.

    The key of a server lies locked in its database, so `open` looks into a copy that holds only these `tables`.
    """

    tables: frozenset[str]
    open: Callable[[Copy, Path], artifacts.Cipher | None]
    """Gets that copy and an empty folder. It raises when the secret of this server does not open the key."""


class Copy:
    """Some tables of a backup, for a moment. Whatever is written here is taken back."""

    def __init__(self, connection: sa.Connection) -> None:
        self._sessions = sessionmaker(connection, join_transaction_mode="create_savepoint")

    def session(self) -> AbstractContextManager[Session]:
        """The same as in `Database`."""
        return self._sessions.begin()

    read_session = session


# --- Into an empty installation ---------------------------------------------------------------------------------


def restore(
    settings: Settings,
    modules: Sequence[ModuleInfo],
    which: str,
    *,
    prefix: str | None = None,
    failed_at: datetime | None = None,
    progress: Progress = silent,
    key: FilesKey | None = None,
) -> Report | None:
    """Bring a backup back. Returns None when an earlier call has done it already.

    The files come first, and the database at the end in one step. So a restore that stops in the middle leaves an
    installation that is still empty, and the next try goes on with the files that are missing.
    """
    server = settings.server
    if server is None:
        raise ValueError("only a team server has backups")
    began, clock = utc_now(), time.monotonic()
    database = open_database(server)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        with (
            TemporaryDirectory(dir=settings.data_dir) as folder,
            explained(),
            database.engine.connect() as connection,  # egress: see `connector`
        ):
            connection.scalar(sa.select(sa.func.pg_advisory_lock(MIGRATION_LOCK)))
            if done := _look(connection):
                if which not in ("latest", done):
                    raise DatabaseNotEmptyError
                return None
            connection.commit()  # The lock stays until the connection ends.
            place = Place(server, Path(folder), prefix)
            head = place.find(which)
            index = _index(place, head)
            store = storage_of(server)
            with _encrypted(connection, place, index, key, Path(folder)), store.explained():
                _files(place, index, _Bring(store, Path(folder)), progress)
            rows = _fill_for_good(connection, database, modules, place, index, progress)
            report = Report(
                backup_id=head.id,
                installation=head.installation,
                snapshot_at=head.snapshot_at.isoformat(timespec="seconds"),
                is_complete=head.is_complete,
                rows_by_part=rows,
                files=index["files"]["count"],
                size=index["files"]["size"],
                missing=index["missing"],
                secrets=sorted(set(index["secrets"]) - set(server.secrets)),
                seconds=time.monotonic() - clock,
                lost_seconds=max(0.0, ((failed_at or began) - head.snapshot_at).total_seconds()),
            )
            _take_over(connection, server, report)
            connection.commit()
            return report
    finally:
        database.close()


def _look(connection: sa.Connection) -> str | None:
    """Return the ID of the backup that is here already. Raises when something else is."""
    there = sa.inspect(connection).get_table_names()
    if not there:
        return None
    if ServerRow.__tablename__ in there:
        columns = {it["name"] for it in sa.inspect(connection).get_columns(ServerRow.__tablename__)}
        if ServerRow.restored_from.key in columns:
            done = connection.scalar(sa.select(ServerRow.restored_from))
            if done:
                return str(done)
    raise DatabaseNotEmptyError


@contextmanager
def _encrypted(
    connection: sa.Connection,
    place: Place,
    index: dict[str, Any],
    key: FilesKey | None,
    folder: Path,
) -> Iterator[None]:
    """Inside, files are written as the server of the backup did it, because this one will read them like that."""
    if key is None:
        yield
        return
    connection.begin()
    cursor, there, _ = _empty_tables(connection, index)
    saved = [table for table in index["tables"] if table["name"] in key.tables]
    _fill_tables(cursor, there, saved, place, silent)
    cipher = key.open(Copy(connection), folder / "private")
    connection.rollback()  # The tables go away. The lock on the installation stays.
    artifacts.use_cipher(cipher)
    try:
        yield
    finally:
        artifacts.use_cipher(None)


def _fill_for_good(
    connection: sa.Connection,
    database: db.Database,
    modules: Sequence[ModuleInfo],
    place: Place,
    index: dict[str, Any],
    progress: Progress,
) -> dict[str, int]:
    connection.begin()  # Without this, each migration would be saved by itself.
    try:
        rows = _fill(connection, place, index, progress)
        database.migrate_together(modules, connection)
    except BaseException:
        connection.invalidate()  # It may be in the middle of a copy. PostgreSQL then takes everything back.
        raise
    return rows


def _take_over(connection: sa.Connection, server: ServerSettings, report: Report) -> None:
    """Make this the server of the data, which waits until an admin lets it work."""
    now = utc_now()
    connection.execute(
        sa.update(ServerRow).values(
            installation=server.installation,
            restored_from=report.backup_id,
            restored_at=now,
            restore_report=report.as_json(),
            on_hold_since=now,
        )
    )
    # The backup that made this copy was running at that moment.
    connection.execute(
        sa.delete(JobRow).where(JobRow.kind.in_([BACKUP, TEST]), JobRow.finished_at.is_(None))
    )


# --- Trying it out ------------------------------------------------------------------------------------------------


def try_out(
    server: ServerSettings, place: Place, head: Head, *, progress: Progress = silent
) -> Report:
    """Read everything that a backup holds, and fill a schema with it that nobody ever sees.

    Raises `BackupDamagedError`, which names every damaged piece.
    """
    clock = time.monotonic()
    index = _index(place, head)
    damaged = _damaged_rows(place, index)
    files = _Compare()
    _files(place, index, files, progress)
    damaged |= files.damaged
    if damaged:
        raise BackupDamagedError(
            f"{len(damaged)} parts of the backup of {head.snapshot_at:%Y-%m-%d %H:%M} UTC are gone or were changed.",
            damaged,
        )
    with _scratch(server) as connection:
        rows = _fill(connection, place, index, progress)
        _compare_files(connection, files.found, index)
    return Report(
        backup_id=head.id,
        installation=head.installation,
        snapshot_at=head.snapshot_at.isoformat(timespec="seconds"),
        is_complete=head.is_complete,
        rows_by_part=rows,
        files=len(files.found),
        size=index["files"]["size"],
        missing=index["missing"],
        secrets=[],
        seconds=time.monotonic() - clock,
    )


@contextmanager
def _scratch(server: ServerSettings) -> Iterator[sa.Connection]:
    """Return a connection whose tables go to a schema of their own. In the end, PostgreSQL takes all of it back."""
    connect = connector(server)

    def beside() -> Any:
        connection = connect()
        connection.cursor().execute(f"SET search_path TO {SCRATCH}")
        connection.commit()
        return connection

    engine = sa.create_engine("postgresql+pg8000://", creator=beside, poolclass=sa.NullPool)
    with explained(), engine.connect() as connection:  # egress: see `connector`
        may = sa.text("SELECT has_database_privilege(current_database(), 'CREATE')")
        if not connection.scalar(may):
            raise NoRoomToTryError(server.database.name, server.database.user)
        connection.execute(sa.schema.CreateSchema(SCRATCH))
        try:
            yield connection
        finally:
            connection.invalidate()


def _damaged_rows(place: Place, index: dict[str, Any]) -> set[str]:
    names = {piece for table in index["tables"] for piece in table["pieces"]}
    with Conveyor() as conveyor:
        found = conveyor.in_order(lambda name: _is_damaged(place, name), sorted(names))
        return {name for name, damaged in zip(sorted(names), found, strict=True) if damaged}


def _is_damaged(place: Place, name: str) -> bool:
    try:
        place.get(name)
    except BackupDamagedError:
        return True
    return False


def _compare_files(connection: sa.Connection, found: set[str], index: dict[str, Any]) -> None:
    """Every file that an object of the database needs has to be in the backup, or on the list of the missing."""
    uses = connection.execute(sa.text("SELECT DISTINCT digest, project_id FROM core_file_uses"))
    needed = {artifacts.name_of(digest, project_id) for digest, project_id in uses}
    needed -= found
    needed -= {file["name"] for file in index["missing"]}
    needed -= set(index["missing_before"])
    if needed:
        raise BackupDamagedError(f"the database needs {len(needed)} files that are not in it.")


# --- The database ---------------------------------------------------------------------------------------------------


def _index(place: Place, head: Head) -> dict[str, Any]:
    index = place.index(head)
    if index["format"] > FORMAT:
        raise db.WorkspaceTooNewError("backup")
    db.refuse_newer({name: set(numbers) for name, numbers in index["revisions"].items()})
    for file in index["missing"]:
        file.setdefault("name", file.get("digest"))  # as in the first format
    return index


def _fill(
    connection: sa.Connection, place: Place, index: dict[str, Any], progress: Progress
) -> dict[str, int]:
    """Make the tables, fill them, and compare. Returns the number of rows by part of the app."""
    cursor, there, links = _empty_tables(connection, index)
    rows = _fill_tables(cursor, there, index["tables"], place, progress)
    for table, name, definition in links:
        try:
            cursor.execute(f"ALTER TABLE {table} ADD CONSTRAINT {quoted(name)} {definition}")
        except Exception as error:
            raise BackupDamagedError(
                f"rows in {table} belong to others that are not there ({name})."
            ) from error
    for name in there:
        cursor.execute(f"ALTER TABLE {quoted(name)} ENABLE TRIGGER USER")
    for name, last in index["sequences"].items():
        cursor.execute("SELECT setval(%s::regclass, %s)", (quoted(name), last))
    return rows


def _empty_tables(
    connection: sa.Connection, index: dict[str, Any]
) -> tuple[Any, dict[str, Table], list[tuple[str, str, str]]]:
    """Make the tables as they were, without a row, a trigger or a link between them. Returns the links."""
    db.make_tables(index["revisions"], connection)
    cursor = connection.connection.cursor()
    for statement in PLAIN_TEXT:
        cursor.execute(statement)
    there = {table.name: table for table in tables(cursor)}
    links = _drop_links(cursor)
    for name in there:
        cursor.execute(f"ALTER TABLE {quoted(name)} DISABLE TRIGGER USER")
    if there:  # A migration may have written the first rows.
        cursor.execute(f"TRUNCATE {', '.join(map(quoted, there))}")
    return cursor, there, links


def _fill_tables(
    cursor: Any,
    there: dict[str, Table],
    wanted: Sequence[dict[str, Any]],
    place: Place,
    progress: Progress,
) -> dict[str, int]:
    rows: Counter[str] = Counter()
    with Conveyor() as conveyor:
        for number, saved in enumerate(wanted):
            progress(number, len(wanted), "Filling the database")
            _fill_table(cursor, there.get(saved["name"]), saved, conveyor, place.get)
            rows[saved["name"].partition("_")[0]] += saved["rows"]
    return dict(rows)


def _drop_links(cursor: Any) -> list[tuple[str, str, str]]:
    """Take the links between tables away, so that the tables can be filled in any order."""
    cursor.execute(
        "SELECT conrelid::regclass::text, conname::text, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE contype = 'f' AND connamespace = current_schema()::regnamespace"
    )
    links = [tuple(row) for row in cursor.fetchall()]
    for table, name, _ in links:
        cursor.execute(f"ALTER TABLE {table} DROP CONSTRAINT {quoted(name)}")
    return links


def _fill_table(
    cursor: Any,
    table: Table | None,
    saved: dict[str, Any],
    conveyor: Conveyor,
    get: Callable[[str], bytes],
) -> None:
    name, columns = saved["name"], saved["columns"]
    if table is None or set(table.columns) != set(columns):
        raise BackupDamagedError(f"the table {name} does not have the columns that it had.")
    if not saved["rows"]:
        return
    into = f"COPY {quoted(name)} ({', '.join(map(quoted, columns))}) FROM STDIN"
    cursor.execute(into, stream=conveyor.in_order(get, saved["pieces"]))
    back = Digest()
    cursor.execute(Table(name, tuple(columns), ()).rows(), stream=back)
    if (back.rows, back.text()) != (saved["rows"], saved["digest"]):
        raise BackupDamagedError(f"the rows of the table {name} are not the ones that were saved.")


# --- The files --------------------------------------------------------------------------------------------------------


class _Compare:
    """Compares each file with its digest."""

    def __init__(self) -> None:
        self.found: set[str] = set()
        self.damaged: set[str] = set()

    def take(self, name: str, blocks: Iterable[bytes], pieces: list[str]) -> None:
        content = hashlib.sha256()
        try:
            for block in blocks:
                content.update(block)
        except BackupDamagedError as error:
            self.damaged.update(error.pieces)
            return
        if content.hexdigest() != artifacts.read_name(name)[0]:
            self.damaged.update(pieces)
        self.found.add(name)


class _Bring:
    """Puts each file into the storage of this server, unless it is there."""

    def __init__(self, store: artifacts.Store, folder: Path) -> None:
        self._store = store
        self._folder = folder

    def take(self, name: str, blocks: Iterable[bytes], _pieces: list[str]) -> None:
        if self._is_there(name):
            return
        digest, project_id = artifacts.read_name(name)
        file = self._folder / f"{new_id()}.part"
        content = hashlib.sha256()
        try:
            with file.open("xb") as raw:
                cipher = artifacts.cipher(project_id)
                sealed = cipher.writer(raw) if cipher else None
                for block in blocks:
                    content.update(block)
                    (sealed or raw).write(block)
                if sealed:
                    sealed.finish(digest)
            if content.hexdigest() != digest:
                raise BackupDamagedError(f"the file {digest[:12]}… is not the one that was saved.")
            self._store.add(file, name)
        except OSError as error:
            if disks.is_full(error):
                raise disks.DiskFullError(self._folder, artifacts.BLOCK) from error
            raise
        finally:
            disks.remove(file)

    def _is_there(self, name: str) -> bool:
        """An earlier try may have brought it. Look at the content, because this is an unknown bucket."""
        if self._store.size(name) is None:
            return False
        content = hashlib.sha256()
        digest, project_id = artifacts.read_name(name)
        cipher = artifacts.cipher(project_id)
        try:
            raw = self._store.open(name)
            with cipher.reader(raw, digest) if cipher else raw as file:
                while block := file.read(artifacts.BLOCK):
                    content.update(block)
        except StorageError:
            return False
        return content.hexdigest() == digest


def _files(
    place: Place, index: dict[str, Any], worker: _Compare | _Bring, progress: Progress
) -> None:
    """Give every file of a backup to the worker: small ones at the same time, large ones one after the other."""
    total, done = index["files"]["size"], 0
    with Conveyor() as conveyor, Conveyor() as ahead:
        waiting = []
        for lines in ahead.in_order(place.get, index["files"]["pieces"]):
            for line in lines.splitlines():
                file = json.loads(line)
                name, pieces = file.get("name") or file["digest"], file["pieces"]
                if len(pieces) > 1:
                    worker.take(name, ahead_of(conveyor, place, pieces), pieces)
                else:
                    small = conveyor.add(worker.take, name, map(place.get, pieces), pieces)
                    waiting.append(small)
                done += file["size"]
                progress(done, total, "Reading the files")
        for small in waiting:
            small.result()


def ahead_of(conveyor: Conveyor, place: Place, pieces: list[str]) -> Iterator[bytes]:
    """Load the pieces of a large file a few steps ahead."""
    return conveyor.in_order(place.get, pieces)

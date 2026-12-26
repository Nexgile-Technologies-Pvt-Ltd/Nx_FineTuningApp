"""The workspace database.

Use it from a service like this:

    from nx_engine.core import db

    with db.session() as session:          # read and write, one at a time
        session.add(row)

    with db.read_session() as session:     # read only, any number at once
        ...

`session()` commits when the block ends and rolls back when it raises. SQLite allows one writer at a time,
so writers wait in line inside the engine. PostgreSQL would allow many, but then two of them could read the same row,
decide, and write it back. So a lock lets only one in there too, also from other processes. Keep a `session()` block
short: no model calls, no downloads.

A service that calls another one inside its block, for example to write to the activity log, needs nothing
special: the second block joins the first, and both are saved together or not at all.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import importlib
import logging
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import InstrumentedAttribute, Session, sessionmaker

from .disks import NEEDED_FREE, DiskFullError, size_text
from .errors import AppError, ConflictError, InvalidError, NotAvailableError, StorageError
from .modules import CORE, ModuleInfo, all_modules
from .slow_queries import MissingIndex, SlowQueries, missing_indexes
from .types import Page, PageRequest

log = logging.getLogger(__name__)

BUSY_TIMEOUT = 15.0
"""Seconds that SQLite waits for a lock before it gives up."""
WAIT_FOR_TURN = 60.0
"""Seconds that a thread waits for the writers before it (proposed)."""
ONE_WRITER = 0x6E78_0003
"""The lock of the one that writes to PostgreSQL. `core/server.py` has 0x6E78_0001 and 0x6E78_0002."""
WAL_WARNING = 256 * 1024 * 1024
"""Size of the write-ahead log that is worth a warning (proposed)."""
VERSION_TABLE = "alembic_version_"

_NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class UtcDateTime(sa.types.TypeDecorator[datetime]):
    """A moment in UTC. SQLite has no time zones, so this puts UTC back when it reads."""

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("a time without a time zone cannot be saved")
        return value.astimezone(UTC)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        stored: datetime = value
        return stored.replace(tzinfo=UTC) if stored.tzinfo is None else stored.astimezone(UTC)


TYPES: dict[Any, Any] = {datetime: UtcDateTime(), int: sa.BigInteger(), str: sa.Text()}
"""Set `type_annotation_map = db.TYPES` on your module's `Base`."""


def metadata_for(module: str) -> sa.MetaData:
    """Return the table collection of one module. Its table names must start with the module's name."""
    metadata = sa.MetaData(naming_convention=_NAMING, info={"module": module})

    @sa.event.listens_for(sa.Table, "after_parent_attach")
    def _check_name(table: sa.Table, parent: sa.MetaData) -> None:
        if parent is metadata and not table.name.startswith(f"{module}_"):
            raise ValueError(
                f"Table `{table.name}` belongs to module `{module}`: name it `{module}_{table.name}`"
            )

    return metadata


class WorkspaceDamagedError(StorageError):
    """The database file cannot be read any more."""

    code = "core.workspace_damaged"
    status = 409
    title = "The workspace is damaged"

    def __init__(self, detail: str = "The database of this workspace is damaged.") -> None:
        super().__init__(
            detail, next_step="Go back to the latest good copy. The damaged file is kept."
        )


class DatabaseBusyError(StorageError):
    """Something else holds the database for too long."""

    code = "core.database_busy"
    status = 503
    title = "The workspace is busy"

    def __init__(self) -> None:
        super().__init__(
            "The workspace was busy for too long, so this step was not saved.",
            next_step="Wait a moment, then try again.",
        )


class _WriteQueue:
    """Lets one thread write at a time, in the order in which they asked."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: deque[threading.Event] = deque()
        self._taken = False

    @contextmanager
    def turn(self) -> Iterator[None]:
        with self._lock:
            mine = threading.Event()
            if self._taken:
                self._waiting.append(mine)
            else:
                self._taken = True
                mine.set()
        if not mine.wait(WAIT_FOR_TURN):
            with self._lock:
                if not mine.is_set():
                    self._waiting.remove(mine)
                    raise DatabaseBusyError
        try:
            yield
        finally:
            with self._lock:
                if self._waiting:
                    self._waiting.popleft().set()
                else:
                    self._taken = False


@dataclass(frozen=True)
class _Open:
    """The `session()` block that this thread is in."""

    session: Session
    task: object | None
    after: list[Callable[[], None]] = field(default_factory=list)
    """What to do once the block is saved."""


class SqliteFiles(Protocol):
    """How a SQLite file is opened. `security` gives one that encrypts (docs/decisions/E20.2.md)."""

    @property
    def driver(self) -> Any:
        """`sqlite3`, or a module that works like it."""

    def connect(self, file: Path, *, timeout: float) -> Any:
        """Open the database of a workspace, or a copy of it."""


class PlainFiles:
    """SQLite as Python brings it, without encryption."""

    driver = sqlite3

    def connect(self, file: Path, *, timeout: float) -> sqlite3.Connection:
        """Connections may move between threads, and transactions are ours."""
        return sqlite3.connect(file, timeout=timeout, check_same_thread=False, isolation_level=None)


PLAIN = PlainFiles()


def _name_refused_rows(context: sa.engine.ExceptionContext) -> sa.exc.IntegrityError | None:
    """The driver calls each error of PostgreSQL a `ProgrammingError`. With SQLite, a row that breaks a rule of its
    table is an `IntegrityError`, and that is what the modules catch.
    """
    # Class 23 of https://www.postgresql.org/docs/current/errcodes-appendix.html: a row that is there already, points
    # to nothing, or lacks a value.
    error = context.original_exception
    said = error.args[0] if error.args else None
    if not isinstance(said, dict) or not str(said.get("C")).startswith("23"):
        return None
    hides = bool(context.engine and context.engine.hide_parameters)
    return sa.exc.IntegrityError(context.statement, context.parameters, error, hides)


class Database:
    """One open workspace database: a SQLite file, or a PostgreSQL database for the team server."""

    def __init__(
        self,
        source: Path | sa.URL,
        files: SqliteFiles = PLAIN,
        *,
        connect: Callable[[], Any] | None = None,
    ) -> None:
        """`connect` opens a connection to the PostgreSQL database of a team server."""
        self.file = source if isinstance(source, Path) else None
        if isinstance(source, Path):
            source.parent.mkdir(parents=True, exist_ok=True)
            self.engine = sa.create_engine(
                sa.URL.create("sqlite+pysqlite", database=str(source)),
                module=files.driver,
                creator=lambda: files.connect(source, timeout=BUSY_TIMEOUT),
                pool_size=10,
                max_overflow=50,
            )
            sa.event.listen(self.engine, "connect", _prepare_sqlite)
            sa.event.listen(self.engine, "begin", _begin_sqlite)
        elif connect:
            # The database may restart, or a firewall may forget a connection, so each one is tried before it is used.
            self.engine = sa.create_engine(
                source, creator=connect, pool_pre_ping=True, pool_size=10, max_overflow=20
            )
        else:
            self.engine = sa.create_engine(source)
        if self.file is None:
            # The driver sends the rows of an INSERT one after the other, and each waits for its answer. SQLAlchemy can
            # put up to 1,000 rows into one statement instead (E02.6).
            self.engine.dialect.use_insertmanyvalues_wo_returning = True
            sa.event.listen(self.engine, "handle_error", _name_refused_rows)
        self.slow = SlowQueries(self.engine)
        self._queue = _WriteQueue()
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)
        self._here = threading.local()
        self._readers: dict[int, float] = {}
        self._warned_at = 0

    @property
    def path(self) -> Path:
        """The SQLite file. For the folder of the workspace use `host.workspace().folder`, which the server has too."""
        if self.file is None:
            raise RuntimeError("A PostgreSQL database has no file. Use `host.workspace().folder`.")
        return self.file

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Read and write. Commits at the end of the block, rolls back when the block raises.

        A block inside another block of the same thread joins it: both are saved, or neither is. When the inner
        block raises and the outer one catches it, only the inner one is rolled back.
        """
        with self._explained():
            if outer := self._open_here():
                waiting = len(outer.after)
                try:
                    with outer.session.begin_nested():
                        yield outer.session
                except BaseException:
                    del outer.after[waiting:]
                    raise
                return
            with self._queue.turn(), self._sessions.begin() as session:
                connection = session.connection(execution_options={"nx_write": True})
                if self.file is None:
                    _wait_for_other_writers(connection)
                self._here.open = opened = _Open(session, _task())
                try:
                    yield session
                finally:
                    self._here.open = None
        for action in opened.after:
            action()
        self._watch_wal()

    def after_commit(self, action: Callable[[], None]) -> None:
        """Do something once the block that this thread is in is saved, or now when it is in none."""
        if outer := self._open_here():
            outer.after.append(action)
        else:
            action()

    @contextmanager
    def read_session(self) -> Iterator[Session]:
        """Read only. Any number can run at once, also while a write is running.

        Inside a `session()` block of the same thread it also sees what that block has changed so far.
        """
        with self._explained():
            if outer := self._open_here():
                yield outer.session
                return
            mark = object()
            self._readers[id(mark)] = time.monotonic()
            try:
                with self._sessions() as session:
                    yield session
            finally:
                self._readers.pop(id(mark), None)

    def _open_here(self) -> _Open | None:
        found: _Open | None = getattr(self._here, "open", None)
        if found is None:
            return None
        if found.task is not _task():
            raise RuntimeError(
                "Another task is inside `db.session()`. Do not `await` in that block, or call the service "
                "from a normal `def` route."
            )
        return found

    @contextmanager
    def _explained(self) -> Iterator[None]:
        """Turn errors that a person can act on into words."""
        try:
            yield
        except sa.exc.DBAPIError as error:
            if problem := self._problem(error.orig):
                raise problem from error
            raise

    def _problem(self, error: BaseException | None) -> StorageError | None:
        # https://www.sqlite.org/rescode.html
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if code == sqlite3.SQLITE_FULL and self.file:
            return DiskFullError(self.file.parent, max(NEEDED_FREE, 2 * self.wal_bytes()))
        if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return WorkspaceDamagedError()
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return DatabaseBusyError()
        # https://www.postgresql.org/docs/current/errcodes-appendix.html: lock_not_available and deadlock_detected
        said = error.args[0] if error and error.args else None
        if isinstance(said, dict) and said.get("C") in ("55P03", "40P01"):
            return DatabaseBusyError()
        return None

    # --- The write-ahead log ---

    def wal_bytes(self) -> int:
        """Return the size of the write-ahead log. It cannot shrink while an old read is still open."""
        try:
            return self.file.with_name(f"{self.file.name}-wal").stat().st_size if self.file else 0
        except OSError:
            return 0

    def longest_read(self) -> float:
        """Return for how many seconds the oldest open `read_session()` has been open."""
        started = min(list(self._readers.values()), default=None)
        return 0.0 if started is None else time.monotonic() - started

    def _watch_wal(self) -> None:
        size = self.wal_bytes()
        if size < WAL_WARNING:
            self._warned_at = 0
        elif size >= 2 * self._warned_at:
            self._warned_at = size
            log.warning(
                "The write-ahead log has grown to %s. A read has been open for %.0f seconds, and it cannot shrink "
                "before that read ends.",
                size_text(size),
                self.longest_read(),
            )

    # --- Tables ---

    def pending(self, modules: Iterable[ModuleInfo]) -> list[ModuleInfo]:
        """Return the modules whose tables are older than this version of the app. Raises `WorkspaceTooNewError`.

        A team server can also use the tables of a newer version, as long as that one only added things.
        """
        known = {module.name: module for module in (CORE, *all_modules())}
        newer: dict[str, str] = {}
        with self._explained(), self.engine.connect() as connection:
            versions = _versions(connection)
            if self.file is None:
                from . import steps

                ours = {name: _revisions(module) for name, module in known.items()}
                newer = steps.that_break(versions, ours, connection)
        for name, why in newer.items():
            if why:
                raise ServerTooNewError(name, why)
        refuse_newer({name: found for name, found in versions.items() if name not in newer})
        waiting = []
        wanted = {CORE.name, *(module.name for module in modules)} - newer.keys()
        for name, module in known.items():
            if name in wanted and versions.get(name, set()) != newest_steps(module):
                waiting.append(module)
        return waiting

    def migrate(self, modules: Iterable[ModuleInfo]) -> None:
        """Bring the tables of the core and of these modules to the newest version."""
        with self._queue.turn(), self._explained():
            for module in (CORE, *modules):
                with self.engine.connect().execution_options(nx_write=True) as connection:
                    _migrate(module, connection)

    def migrate_together(self, modules: Iterable[ModuleInfo], connection: sa.Connection) -> None:
        """Do the same in the transaction of this connection, for a team server.

        PostgreSQL takes all of it back when one step fails. What each step did is noted for the version before.
        """
        from . import steps

        versions = _versions(connection)
        with steps.watched(connection) as (done, on_step):
            for module in (CORE, *modules):
                # What a newer version has added stays, see `pending`.
                if versions.get(module.name, set()) <= _revisions(module):
                    _migrate(module, connection, on_step)
        steps.remember(done, connection)

    def missing_indexes(self, modules: Iterable[ModuleInfo]) -> list[MissingIndex]:
        """Return the indexes that these modules name and that this database does not have."""
        return missing_indexes(
            self.engine,
            [
                importlib.import_module(f"{module.package}.models").Base.metadata
                for module in (CORE, *modules)
                if any(module.migrations.glob("*.py"))
            ],
        )

    def size_bytes(self) -> int:
        """Return how much room the database takes."""
        if self.file is not None:
            return self.file.stat().st_size
        with self.read_session() as session:
            return int(session.scalar(sa.text("SELECT pg_database_size(current_database())")) or 0)

    def close(self) -> None:
        """Close every connection. SQLite then folds the write-ahead log into the database."""
        self.engine.dispose()


class WorkspaceTooNewError(ConflictError):
    """A newer version of the app has changed this workspace."""

    code = "core.workspace_too_new"
    title = "This workspace needs a newer version of the app"

    def __init__(self, part: str) -> None:
        super().__init__(
            f"This workspace was last used with a newer version of the app (part “{part}”). It was not changed.",
            next_step="Update the app, then open the workspace again.",
        )


class ServerTooNewError(WorkspaceTooNewError):
    """A newer version has changed the database of a team server so that this one cannot work with it (E02.5)."""

    title = "The database needs a newer version of the server"

    def __init__(self, part: str, change: str) -> None:
        AppError.__init__(
            self,
            f"A newer version of the server has changed the tables of the part “{part}”: {change}",
            next_step="Install the newer version again, or restore the last backup from before the upgrade.",
        )


def refuse_newer(versions: Mapping[str, set[str]]) -> None:
    """Raise `WorkspaceTooNewError` when a newer app made these tables. `versions` has the revisions by module."""
    known = {module.name: module for module in (CORE, *all_modules())}
    for name, revisions in versions.items():
        if name not in known or not revisions <= _revisions(known[name]):
            raise WorkspaceTooNewError(name)


def make_tables(versions: Mapping[str, Iterable[str]], connection: sa.Connection) -> None:
    """Make empty tables as an older version of the app had them, to fill them from a backup."""
    for module in (CORE, *all_modules()):
        for revision in versions.get(module.name, ()):
            command.upgrade(alembic_config(module, connection), revision)


def _versions(connection: sa.Connection) -> dict[str, set[str]]:
    """The revisions of the tables in this database, by module."""
    return {
        name.removeprefix(VERSION_TABLE): set(
            connection.scalars(sa.text(f'SELECT version_num FROM "{name}"'))  # noqa: S608
        )
        for name in sa.inspect(connection).get_table_names()
        if name.startswith(VERSION_TABLE)
    }


def _migrate(
    module: ModuleInfo,
    connection: sa.Connection,
    on_step: Callable[[str, str], None] | None = None,
) -> None:
    if any(module.migrations.glob("*.py")):
        config = alembic_config(module, connection)
        config.attributes["on_step"] = on_step
        command.upgrade(config, "head")


def _revisions(module: ModuleInfo) -> set[str]:
    if not any(module.migrations.glob("*.py")):
        return set()
    scripts = ScriptDirectory.from_config(alembic_config(module))
    return {script.revision for script in scripts.walk_revisions()}


def newest_steps(module: ModuleInfo) -> set[str]:
    """The last step of the migrations of a module, or nothing when it has no tables."""
    if not any(module.migrations.glob("*.py")):
        return set()
    return set(ScriptDirectory.from_config(alembic_config(module)).get_heads())


def _task() -> object | None:
    try:
        return asyncio.current_task()
    except RuntimeError:  # not in an event loop
        return None


def _prepare_sqlite(connection: sqlite3.Connection, _record: object) -> None:
    cursor = connection.cursor()
    cursor.execute("PRAGMA journal_mode = WAL")
    cursor.execute("PRAGMA synchronous = FULL")
    cursor.execute("PRAGMA foreign_keys = ON")
    cursor.execute("PRAGMA busy_timeout = 15000")
    cursor.close()


def _begin_sqlite(connection: sa.Connection) -> None:
    # A writer takes the write lock at once. Otherwise two readers that both turn into writers can deadlock.
    write = connection.get_execution_options().get("nx_write")
    connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")


def _wait_for_other_writers(connection: sa.Connection) -> None:
    """Take the lock of the one writer. PostgreSQL gives it back at the end of the transaction."""
    # https://www.postgresql.org/docs/current/explicit-locking.html#ADVISORY-LOCKS
    limit = sa.func.set_config("lock_timeout", f"{int(WAIT_FOR_TURN * 1000)}ms", True)
    connection.execute(sa.select(limit, sa.func.pg_advisory_xact_lock(ONE_WRITER)))


def alembic_config(module: ModuleInfo, connection: sa.Connection | None = None) -> Config:
    """Return the Alembic settings of one module. Each module has its own history and its own version table."""
    config = Config()
    # Alembic reads `%` as the start of a variable, and a folder name may contain one.
    config.set_main_option(
        "script_location", str(Path(__file__).parent / "alembic").replace("%", "%%")
    )
    config.set_main_option("version_locations", str(module.migrations).replace("%", "%%"))
    config.set_main_option("path_separator", "newline")
    config.attributes["module"] = module
    config.attributes["connection"] = connection
    return config


# --- The open workspace -------------------------------------------------------------------------------

_current: Database | None = None
_reason: AppError | None = None


def use(database: Database | None, *, reason: AppError | None = None) -> None:
    """Make this the workspace that `session()` works on. Called at start, and by tests.

    Without a database, `reason` says why none is open.
    """
    global _current, _reason
    _current, _reason = database, reason


def current() -> Database:
    """Return the open workspace database."""
    if _current is None:
        if _reason is not None:
            raise _reason.with_traceback(None)
        raise NotAvailableError(
            "No workspace is open.",
            next_step="Open or create a workspace, then try again.",
            code="core.workspace_not_open",
        )
    return _current


@contextmanager
def session() -> Iterator[Session]:
    """Read and write in the open workspace. See `Database.session`."""
    with current().session() as opened:
        yield opened


@contextmanager
def read_session() -> Iterator[Session]:
    """Read from the open workspace. See `Database.read_session`."""
    with current().read_session() as opened:
        yield opened


def after_commit(action: Callable[[], None]) -> None:
    """Do something once the current `session()` block is saved. See `Database.after_commit`."""
    current().after_commit(action)


def insert(table: Any) -> sqlite.Insert:
    """An `INSERT` that also has `on_conflict_do_nothing()` and `on_conflict_do_update()`, for the open database.

    SQLAlchemy keeps one for each kind of database, and the one for SQLite fails on a team server.
    """
    if current().engine.dialect.name == "postgresql":
        return cast("sqlite.Insert", postgresql.insert(table))  # Both take the same arguments.
    return sqlite.insert(table)


# --- Lists ----------------------------------------------------------------------------------------------


def paginate[Row](
    session: Session,
    query: sa.Select[Row],
    page: PageRequest,
    *,
    key: InstrumentedAttribute[str],
    newest_first: bool = False,
) -> Page[Row]:
    """Return one page of `query`, in the order of `key`, which must be unique (normally the ID).

    Rows that are added or deleted while someone pages through a list never shift the other rows.
    """
    if page.cursor is not None:
        after = _decode_cursor(page.cursor)
        query = query.where(key < after if newest_first else key > after)
    query = query.order_by(key.desc() if newest_first else key.asc()).limit(page.limit + 1)
    rows = list(session.scalars(query))
    more = len(rows) > page.limit
    rows = rows[: page.limit]
    return Page[Any](
        items=rows, next_cursor=_encode_cursor(getattr(rows[-1], key.key)) if more else None
    )


def _encode_cursor(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> str:
    try:
        return base64.b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        ).decode()
    except (binascii.Error, UnicodeDecodeError) as error:
        raise InvalidError(
            "The position in this list is not valid.",
            next_step="Load the list again from the start, without a cursor.",
            code="core.bad_cursor",
        ) from error

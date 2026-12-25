"""The workspace database.

Use it from a service like this:

    from nx_engine.core import db

    with db.session() as session:          # read and write, one at a time
        session.add(row)

    with db.read_session() as session:     # read only, any number at once
        ...

`session()` commits when the block ends and rolls back when it raises. SQLite allows one writer at a time,
so writers wait in line inside the engine. Keep a `session()` block short: no model calls, no downloads.
"""

from __future__ import annotations

import base64
import binascii
import logging
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import InstrumentedAttribute, Session, sessionmaker

from .errors import InvalidError, NotAvailableError
from .modules import ModuleInfo
from .types import Page, PageRequest

log = logging.getLogger(__name__)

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


class Database:
    """One open workspace database."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = sa.create_engine(
            sa.URL.create("sqlite+pysqlite", database=str(path)),
            # SQLAlchemy opens a connection for each session, and SQLite connections may move between threads.
            connect_args={"check_same_thread": False, "timeout": 15, "isolation_level": None},
        )
        sa.event.listen(self.engine, "connect", _prepare_sqlite)
        sa.event.listen(self.engine, "begin", _begin_sqlite)
        self._write_lock = threading.RLock()
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Read and write. Commits at the end of the block, rolls back when the block raises."""
        with (
            self._write_lock,
            self._sessions.begin() as session,
        ):
            session.connection(execution_options={"nx_write": True})
            yield session

    @contextmanager
    def read_session(self) -> Iterator[Session]:
        """Read only. Any number can run at once, also while a write is running."""
        with self._sessions() as session:
            yield session

    def migrate(self, modules: Iterable[ModuleInfo]) -> None:
        """Bring every module's tables to the newest version."""
        with self._write_lock:
            for module in modules:
                if any(module.migrations.glob("*.py")):
                    with self.engine.connect().execution_options(nx_write=True) as connection:
                        command.upgrade(alembic_config(module, connection), "head")

    def close(self) -> None:
        self.engine.dispose()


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


def use(database: Database | None) -> None:
    """Make this the workspace that `session()` works on. Called at start, and by tests."""
    global _current
    _current = database


def current() -> Database:
    """Return the open workspace database."""
    if _current is None:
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

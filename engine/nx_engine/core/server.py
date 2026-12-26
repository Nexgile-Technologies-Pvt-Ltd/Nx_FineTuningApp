"""The team server (R2): one engine that works on PostgreSQL and object storage.

`python -m nx_engine --mode server` starts it, `--migrate` upgrades the database before that, and `--check` says what
is missing for an installation. See docs/decisions/E02.1.md.

A server has one workspace. Its content is in the database and in the storage. The folder on the disk holds only
what is not finished: uploads, logs and the files of training runs.
"""

from __future__ import annotations

import importlib
import logging
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from . import db, disks, outside
from . import workspace as files
from .db import Database
from .errors import AppError, ConflictError, NotAvailableError, StorageError
from .ids import new_id
from .models import ServerRow
from .modules import ModuleInfo
from .settings import Bucket, ServerSettings, Settings
from .types import utc_now
from .workspace import OpenWorkspace, Workspace

if TYPE_CHECKING:
    from .host import Host
    from .object_storage import RemoteStore

log = logging.getLogger(__name__)

NAME = "Team server"
CONNECT_WITHIN = 5.0
OLDEST_POSTGRES = 16
LOCKS = 5_000
"""So many things (tables, indexes, links) PostgreSQL has to be able to lock at once. A restore, and the regular test
of a backup, make all tables in one transaction, which takes about 3,500. See docs/decisions/E02.1.md."""
"""The oldest version that the tests run on."""
LOOK_EVERY = 5.0
SILENT_AFTER = 30.0
"""Seconds without a good look at the database and the storage after which the server is not ready (proposed)."""
ENGINE_LOCK = 0x6E78_0001
MIGRATION_LOCK = 0x6E78_0002
"""Any two numbers do. Nobody else uses the database of this server."""


class DatabaseUnreachableError(NotAvailableError):
    """The database of the server does not answer, or refuses."""

    code = "core.database_unreachable"
    title = "The database cannot be used"

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"The database of the server cannot be used: {reason}",
            next_step="Check the database settings of the Helm chart, the password, and the network of the cluster.",
        )


class NotUpgradedError(NotAvailableError):
    """The migration job did not run, or did not finish."""

    code = "core.database_not_upgraded"
    title = "The database is not ready for this version"

    def __init__(self, parts: Sequence[str]) -> None:
        super().__init__(
            f"The tables of these parts are older than this version of the server: {', '.join(parts)}.",
            next_step="Look at the log of the migration job, then run `helm upgrade` again.",
        )


class MigrationFailedError(StorageError):
    """A step of a migration failed. PostgreSQL took back all of them."""

    code = "core.migration_failed"
    status = 500
    title = "The database could not be upgraded"

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"The database could not be upgraded, and nothing in it was changed. When asked to, {reason}",
            next_step="The server that runs now goes on. Send the log of this job to support.",
        )


class OtherEngineError(ConflictError):
    """Two engines on one database would do the same work twice."""

    code = "core.database_in_use"
    title = "Another engine uses this database"

    def __init__(self) -> None:
        super().__init__(
            "Another engine works with this database. This one waits until it has stopped.",
            next_step="Nothing, during an upgrade. Otherwise look for a second installation with the same database.",
        )


class OtherInstallationError(ConflictError):
    """The database belongs to another installation."""

    code = "core.other_installation"
    title = "This database belongs to another installation"

    def __init__(self, owner: str) -> None:
        super().__init__(
            f"This database belongs to the installation “{owner}”.",
            next_step="Give each installation a database of its own. If this one was moved or renamed, set "
            f"`installation` to `{owner}`.",
        )


# --- The database ----------------------------------------------------------------------------------------------


def connector(server: ServerSettings) -> Callable[[], Any]:
    """Return a function that opens one connection to the database."""
    import pg8000.dbapi  # not in the desktop app

    wanted = server.database
    trusted = ssl.create_default_context() if wanted.encrypted else None
    if trusted and server.ca_file:
        trusted.load_verify_locations(server.ca_file)

    def connect() -> Any:
        with outside.connecting(wanted.host):
            link = (
                socket.create_connection(  # egress: the database that the admin of the server names
                    (wanted.host, wanted.port), CONNECT_WITHIN
                )
            )
        try:
            link.settimeout(None)
            # Send each message at once. Otherwise the system may hold a small one back for 40 milliseconds.
            link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Notice a database that is gone without a word, instead of waiting for it for hours.
            link.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            for name, value in (("TCP_KEEPIDLE", 15), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3)):
                if option := getattr(socket, name, None):
                    link.setsockopt(socket.IPPROTO_TCP, option, value)
            return pg8000.dbapi.connect(  # egress: only the database that the admin of the server names, see `outside.py`
                wanted.user,
                host=wanted.host,
                port=wanted.port,
                database=wanted.name,
                password=wanted.password,
                sock=link,
                ssl_context=trusted or False,
                application_name="nx-engine",
            )
        except BaseException:
            link.close()
            raise

    return connect


def open_database(server: ServerSettings) -> Database:
    """Return the database of a server. It connects with the first call."""
    return Database(sa.URL.create("postgresql+pg8000"), connect=connector(server))


@contextmanager
def explained() -> Iterator[None]:
    """Say in words why the database cannot be used."""
    from pg8000.exceptions import Error  # what the lock gets, which works without SQLAlchemy

    try:
        yield
    except sa.exc.DBAPIError as error:
        raise DatabaseUnreachableError(_reason(error.orig)) from error
    except (OSError, Error) as error:
        raise DatabaseUnreachableError(_reason(error)) from error


def _reason(error: BaseException | None) -> str:
    # https://www.postgresql.org/docs/current/protocol-error-fields.html: M is the message, C the code.
    if error and error.args and isinstance(error.args[0], dict):
        if error.args[0].get("C") == "53200" and "locks" in error.args[0].get("H", ""):
            return "it cannot lock enough tables at once. Raise `max_locks_per_transaction` of PostgreSQL."
        return f"it answers “{error.args[0].get('M', 'an error')}”."
    if isinstance(error, ssl.SSLCertVerificationError):
        return "its certificate is not trusted. Give the certificate of your company in `ca`."
    if isinstance(error, socket.gaierror):
        return "there is no computer with this name."
    if isinstance(error, TimeoutError):
        return f"no answer within {CONNECT_WITHIN:.0f} seconds."
    if isinstance(error, ConnectionRefusedError):
        return "nothing listens at this address."
    return f"{error}." if error else "unknown reason."


class EngineLock:
    """Only one engine works with a database. PostgreSQL lets go of the lock when the connection ends."""

    def __init__(self, server: ServerSettings) -> None:
        self._connect = connector(server)
        self._connection: Any = None

    def take(self) -> None:
        """Raise `OtherEngineError` when another engine has it."""
        self.release()
        connection = self._connect()
        cursor = connection.cursor()
        cursor.execute("SELECT pg_try_advisory_lock(%s)", (ENGINE_LOCK,))
        if not cursor.fetchone()[0]:
            connection.close()
            raise OtherEngineError
        connection.commit()
        self._connection = connection

    def is_held(self) -> bool:
        """Ask the database. False means that the connection has ended, and the lock with it."""
        try:
            self._connection.cursor().execute("SELECT 1")
            self._connection.commit()
        except Exception:
            return False
        return True

    def release(self) -> None:
        """Let go. It is fine when the connection is gone already."""
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                log.debug("The connection that held the lock was gone already")


def storage_of(server: ServerSettings) -> RemoteStore:
    """Return the storage of a server."""
    from .object_storage import open_bucket  # slow to load, and not in the desktop app

    return open_bucket(server)


# --- Opening ---------------------------------------------------------------------------------------------------


def open_server(
    settings: Settings, modules: Sequence[ModuleInfo]
) -> tuple[OpenWorkspace, RemoteStore, EngineLock]:
    """Open the one workspace of a server. Raises when a part cannot be used, and changes no table."""
    server = _server(settings)
    store = storage_of(server)
    store.check()
    lock = EngineLock(server)
    database = open_database(server)
    try:
        with explained():
            lock.take()
            if waiting := database.pending(modules):
                raise NotUpgradedError([module.name for module in waiting])
            with database.read_session() as session:
                row = session.scalars(sa.select(ServerRow)).one_or_none()
        if row is None:
            raise NotUpgradedError(["core"])
        if row.installation != server.installation:
            raise OtherInstallationError(row.installation)
        info = _folder(settings, row.id, row.created_at)
    except BaseException:
        database.close()
        lock.release()
        raise
    return OpenWorkspace(info, database, lock), store, lock


def _server(settings: Settings) -> ServerSettings:
    if settings.server is None:
        raise ValueError("these are not the settings of a server")
    return settings.server


def _folder(settings: Settings, workspace_id: str, created_at: datetime) -> Workspace:
    """The folder may be new, for example when the server moved to another cluster."""
    info = Workspace(workspace_id, NAME, settings.data_dir / "server" / workspace_id, created_at)
    disks.check_folder(info.folder)
    info.folder.mkdir(parents=True, exist_ok=True)
    files.prepare(info)
    return info


def let_work(settings: Settings) -> None:
    """Say from outside the engine that a restored server may start its work. The engine sees it within a minute."""
    server = _server(settings)
    database = open_database(server)
    try:
        with explained(), database.engine.begin() as connection:  # egress: see `connector`
            connection.execute(sa.update(ServerRow).values(on_hold_since=None))
    finally:
        database.close()


def is_on_hold() -> bool:
    """Say whether this server was restored and waits for its admin (E02.3)."""
    with db.read_session() as session:
        return session.scalar(sa.select(ServerRow.on_hold_since)) is not None


def end_hold() -> None:
    """The admin has made sure that the old server is off."""
    with db.session() as session:
        session.execute(sa.update(ServerRow).values(on_hold_since=None))


# --- Before the server starts ------------------------------------------------------------------------------------


def migrate(settings: Settings, modules: Sequence[ModuleInfo]) -> None:
    """Bring all tables to the newest version, in one transaction. When one step fails, nothing has changed, and the
    old version of the server goes on."""
    server = _server(settings)
    database = open_database(server)
    try:
        with explained(), database.engine.connect() as connection:  # egress: see `connector`
            connection.scalar(sa.select(sa.func.pg_advisory_lock(MIGRATION_LOCK)))
            connection.commit()  # the lock stays until this connection ends
            _look_at_owner(connection, server)
            connection.rollback()
            waiting = database.pending(modules)
            with connection.begin(), _taken_back():
                database.migrate_together(modules, connection)
                if connection.scalar(sa.select(ServerRow.id)) is None:
                    row = {"id": new_id(), "installation": server.installation}
                    connection.execute(sa.insert(ServerRow).values(**row, created_at=utc_now()))
            connection.scalar(sa.select(sa.func.pg_advisory_unlock(MIGRATION_LOCK)))
            connection.commit()
        names = ", ".join(module.name for module in waiting) or "nothing"
        log.info("The database is ready. Upgraded: %s", names)
    finally:
        database.close()


@contextmanager
def _taken_back() -> Iterator[None]:
    try:
        yield
    except sa.exc.DBAPIError as error:
        log.exception("The migration failed")
        raise MigrationFailedError(_reason(error.orig)) from error


def _look_at_owner(connection: sa.Connection, server: ServerSettings) -> None:
    """Refuse the database of another installation before anything changes."""
    if sa.inspect(connection).has_table(ServerRow.__tablename__):
        owner = connection.scalar(sa.select(ServerRow.installation))
        if owner not in (None, server.installation):
            raise OtherInstallationError(owner)


NOT_ENCRYPTED = "The connection is not encrypted, so whoever is in this network can read along"
KEY_SERVICE = "key-service.json"
"""`security` reads it, see docs/customer-keys.md."""


@dataclass(frozen=True, slots=True)
class Finding:
    """One thing that `--check` looked at."""

    what: str
    problem: AppError | None = None
    warning: str = ""
    """It works, but the admin should know this about it."""


def check(settings: Settings) -> list[Finding]:
    """Look at everything that an installation needs, before anything is installed."""
    server = _server(settings)
    in_database = "" if server.database.encrypted else NOT_ENCRYPTED
    steps: list[tuple[str, Callable[[], None], str]] = [
        (
            "The database answers, and this user may make tables",
            lambda: _check_database(server),
            in_database,
        ),
        (
            "The storage takes a file, gives it back and deletes it",
            lambda: _check_storage(server),
            _warn_about(server.bucket),
        ),
        ("The folder for unfinished files can be written", lambda: _check_folder(settings), ""),
    ]
    if server.backup:
        steps.append(
            (
                "The place for backups takes a file and deletes it",
                lambda: _check_backups(settings),
                _warn_about(server.backup.bucket),
            )
        )
    if KEY_SERVICE in server.secrets:
        steps.append((f"The file `{KEY_SERVICE}` names a key service", _check_key_service, ""))
    found = []
    for what, step, warning in steps:
        try:
            step()
            found.append(Finding(what, warning=warning))
        except AppError as error:
            found.append(Finding(what, error))
    return found


def _warn_about(bucket: Bucket) -> str:
    return NOT_ENCRYPTED if (bucket.endpoint or "").startswith("http://") else ""


def _check_key_service() -> None:
    """It reads the file and does not ask the key service, because the rules for connections are not there yet."""
    settings = importlib.import_module("nx_engine.modules.security.key_service.settings")
    try:
        settings.from_files()
    except Exception as error:
        code, detail = getattr(error, "code", None), getattr(error, "detail", None)
        if code is None or detail is None:
            raise
        raise NotAvailableError(
            detail, next_step=getattr(error, "next_step", ""), code=code
        ) from error


def _check_database(server: ServerSettings) -> None:
    database = open_database(server)
    try:
        with explained(), database.engine.connect() as connection:  # egress: see `connector`
            version = int(connection.scalar(sa.text("SHOW server_version_num")) or 0) // 10000
            if version < OLDEST_POSTGRES:
                raise DatabaseUnreachableError(
                    f"it is PostgreSQL {version}, and this app needs {OLDEST_POSTGRES} or newer."
                )
            may = sa.text("SELECT has_schema_privilege(current_schema(), 'CREATE')")
            if not connection.scalar(may):
                raise DatabaseUnreachableError(
                    f"the user {server.database.user} may not make tables."
                )
            _check_locks(connection)
            _look_at_owner(connection, server)
    finally:
        database.close()


def _check_locks(connection: sa.Connection) -> None:
    # https://www.postgresql.org/docs/current/runtime-config-locks.html
    each, users, prepared = (
        int(connection.scalar(sa.text(f"SHOW {name}")) or 0)
        for name in ("max_locks_per_transaction", "max_connections", "max_prepared_transactions")
    )
    if each * (users + prepared) < LOCKS:
        raise DatabaseUnreachableError(
            f"it can lock {each * (users + prepared):,} things at once, and this app needs {LOCKS:,}. Set "
            f"`max_locks_per_transaction` to {-(-LOCKS // (users + prepared))} or more, and start PostgreSQL again."
        )


def _check_storage(server: ServerSettings) -> None:
    store = storage_of(server)
    store.check()
    store.try_out()


def _check_backups(settings: Settings) -> None:
    from .backup_place import Place  # needs this file

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    place = Place(_server(settings), settings.data_dir)
    place.check()
    place.try_out()


def _check_folder(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    disks.check_folder(settings.data_dir)
    disks.need_space(settings.data_dir, disks.NEEDED_FREE)
    disks.check_writable(settings.data_dir)


# --- While the server runs -----------------------------------------------------------------------------------------


class Keeper:
    """Opens the server as soon as its database and storage can be used, and looks at them again and again."""

    def __init__(self, host: Host) -> None:
        self._host = host
        self._stop = threading.Event()
        self._looked_at: float | None = None
        self.problem: AppError | None = None
        self._thread = threading.Thread(target=self._run, name="server", daemon=True)

    def start(self) -> None:
        """Look once now, and then in a thread of its own."""
        self._look()
        self._thread.start()

    def stop(self) -> None:
        """Stop looking."""
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()

    def not_ready(self) -> AppError | None:
        """Say why the server cannot answer requests now, or return None."""
        if self.problem:
            return self.problem
        # The last look may still wait for an answer.
        if self._looked_at is None or time.monotonic() - self._looked_at > SILENT_AFTER:
            return DatabaseUnreachableError("no answer, neither from it nor from the storage.")
        return None

    def _run(self) -> None:
        while not self._stop.wait(LOOK_EVERY):
            self._look()

    def _look(self) -> None:
        before = self.problem.code if self.problem else None
        try:
            self._host.look_at_server()
            self.problem = None
        except AppError as error:
            self.problem = error
        except Exception:
            log.exception("The server could not be opened, or looked at")
            self.problem = StorageError(
                "The server ran into an error that it did not expect.",
                next_step="Look at the log of the server.",
            )
        self._looked_at = time.monotonic()
        now = self.problem
        if now and now.code != before:
            log.warning("Not ready: %s %s", now.detail, now.next_step)
        elif before and not now:
            log.info("Ready again")

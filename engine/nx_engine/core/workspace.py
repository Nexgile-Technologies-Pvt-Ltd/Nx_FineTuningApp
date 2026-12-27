"""One workspace on disk: a folder with a database, and everything that keeps the database safe.

<data folder>/workspaces/<workspace id>/
  workspace.json      the name, and which version of the app made it
  workspace.db        the database
  workspace.lock      held while an engine has this workspace open
  workspace.open      is there only while it is open, so it tells after a crash that the last stop was not clean
  artifacts/ runs/ logs/ temp/
  backups/            copies of the database, made before each upgrade and once a day
  damaged/            databases that could not be read, kept for support
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Protocol

import sqlalchemy as sa

from .. import __version__
from . import disks
from .db import (
    BUSY_TIMEOUT,
    PLAIN,
    VERSION_TABLE,
    Database,
    SqliteFiles,
    WorkspaceDamagedError,
    WorkspaceTooNewError,
    refuse_newer,
)
from .errors import AppError, ConflictError, InvalidError, NotFoundError, StorageError
from .ids import new_id
from .modules import ModuleInfo
from .types import utc_now

log = logging.getLogger(__name__)

FORMAT = 1
"""Goes up when the layout of the folder changes in a way that an older app cannot read."""
KEEP_BACKUPS = 5
BACKUP_EVERY = timedelta(days=1)
# Windows takes a lock back some time after the process has ended, and the app starts the engine again at once.
LET_GO_WITHIN = 5.0 if sys.platform == "win32" else 0.0  # seconds


@dataclass(frozen=True, slots=True)
class Workspace:
    """A workspace and where its parts are."""

    id: str
    name: str
    folder: Path
    created_at: datetime

    @property
    def database(self) -> Path:
        return self.folder / "workspace.db"

    @property
    def artifacts(self) -> Path:
        return self.folder / "artifacts"

    @property
    def runs(self) -> Path:
        return self.folder / "runs"

    @property
    def logs(self) -> Path:
        return self.folder / "logs"

    @property
    def temp(self) -> Path:
        """For files that a job or worker needs for a moment. Emptied when the workspace opens."""
        return self.folder / "temp"

    @property
    def backups(self) -> Path:
        return self.folder / "backups"


@dataclass(frozen=True, slots=True)
class Backup:
    """A copy of the database of a workspace."""

    file: Path
    made_at: datetime
    reason: str
    """`daily` or `upgrade`."""
    size: int


class WorkspaceInUseError(ConflictError):
    """Another engine has this workspace open."""

    code = "core.workspace_in_use"
    title = "This workspace is already open"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"“{name}” is already open in another copy of the app.",
            next_step="Use the window that is already open, or close it and try again.",
        )


class WorkspaceNotFoundError(NotFoundError):
    """There is no workspace in this folder."""

    code = "core.workspace_not_found"

    def __init__(self, folder: Path | None = None) -> None:
        place = f" in {folder}" if folder else ""
        super().__init__(
            f"There is no workspace{place}.",
            next_step="If you moved or renamed the folder, choose where it is now.",
        )


class UpgradeFailedError(StorageError):
    """The tables could not be brought to the newest version."""

    code = "core.upgrade_failed"
    status = 500
    title = "The workspace could not be upgraded"

    def __init__(self) -> None:
        super().__init__(
            f"This workspace could not be upgraded to version {__version__} of the app. It is back as it was before, "
            "and nothing was lost.",
            next_step="Install the version of the app that you used before, or send a diagnostics file to support.",
        )


class NoBackupError(NotFoundError):
    """There is no copy that can be read."""

    code = "core.no_backup"

    def __init__(self) -> None:
        super().__init__(
            "There is no good copy of this workspace on this computer.",
            next_step="Restore the workspace from a backup file, if you have one, or start a new workspace.",
        )


# --- The folder --------------------------------------------------------------------------------------------


def create(folder: Path, name: str) -> Workspace:
    """Make a new, empty workspace in a folder that does not exist yet, or is empty."""
    disks.check_folder(folder)
    disks.need_space(folder, disks.NEEDED_FREE)
    if folder.exists() and any(folder.iterdir()):
        raise ConflictError(
            f"The folder {folder} is not empty.",
            next_step="Choose an empty folder, or a new name.",
            code="core.folder_not_empty",
        )
    workspace = Workspace(id=new_id(), name=name, folder=folder, created_at=utc_now())
    folder.mkdir(parents=True, exist_ok=True)
    workspace.database.touch()
    # Last, because a folder counts as a workspace as soon as this file is there.
    _write_info(workspace)
    return workspace


def read(folder: Path) -> Workspace:
    """Read `workspace.json`. Raises `WorkspaceNotFoundError` when the folder holds no workspace."""
    file = folder / "workspace.json"
    try:
        data = json.loads(disks.patiently(lambda: file.read_text(encoding="utf-8")))
        if data["format"] > FORMAT:
            raise WorkspaceTooNewError("workspace folder")
        return Workspace(
            id=data["id"],
            name=data["name"],
            folder=folder,
            created_at=datetime.fromisoformat(data["created_at"]),
        )
    except (FileNotFoundError, NotADirectoryError):
        raise WorkspaceNotFoundError(folder) from None
    except (ValueError, KeyError, TypeError) as error:
        raise WorkspaceDamagedError(f"The file {file} cannot be read.") from error


def rename(workspace: Workspace, name: str) -> Workspace:
    """Give a workspace another name. Its folder stays."""
    renamed = replace(workspace, name=name)
    _write_info(renamed)
    return renamed


def _write_info(workspace: Workspace) -> None:
    data = {
        "format": FORMAT,
        "id": workspace.id,
        "name": workspace.name,
        "created_at": workspace.created_at.isoformat(),
        "app_version": __version__,
    }
    text = json.dumps(data, ensure_ascii=False, indent=2)
    disks.write_safely(workspace.folder / "workspace.json", text.encode())


# --- Opening -----------------------------------------------------------------------------------------------


class Lock(Protocol):
    """What keeps other engines away."""

    def release(self) -> None: ...


class OpenWorkspace:
    """A workspace that this engine holds. Close it to let go."""

    def __init__(
        self, workspace: Workspace, database: Database, lock: Lock, sqlite: SqliteFiles = PLAIN
    ) -> None:
        self.info = workspace
        self.database = database
        self.sqlite = sqlite
        self._lock = lock

    def rename(self, name: str) -> None:
        self.info = rename(self.info, name)

    def close(self) -> None:
        """Close the database and let go of the folder."""
        self.database.close()
        disks.remove(_open_mark(self.info))
        self._lock.release()


def open_workspace(
    folder: Path,
    modules: Sequence[ModuleInfo],
    *,
    server: sa.URL | None = None,
    unlock: Callable[[Path], SqliteFiles] | None = None,
) -> OpenWorkspace:
    """Open a workspace: check it, bring it to the newest version, and hold it until it is closed.

    `unlock` gives the way to open its encrypted database, or raises when the user has to do something first.
    `server` is a PostgreSQL database to use instead of the SQLite file (R2). It has its own checks and backups.
    """
    workspace = read(folder)
    disks.check_folder(folder)
    lock = FolderLock(folder / "workspace.lock")
    if not lock.take():
        raise WorkspaceInUseError(workspace.name)
    try:
        crashed = _open_mark(workspace).exists()
        if crashed:
            log.warning("The app did not close this workspace cleanly. Checking all of it.")
        sqlite = unlock(folder) if unlock and server is None else PLAIN
        if server is None:
            check(workspace.database, sqlite, thorough=crashed)
        prepare(workspace)
        database = Database(server or workspace.database, sqlite)
        try:
            if server is None:
                _upgrade(workspace, database, modules, sqlite)
            elif database.pending(modules):
                database.migrate(modules)
            _open_mark(workspace).touch()
        except BaseException:
            database.close()
            raise
    except BaseException:
        lock.release()
        raise
    return OpenWorkspace(workspace, database, lock, sqlite)


def prepare(workspace: Workspace) -> None:
    """Make the folders of a workspace, and remove what was not finished the last time."""
    _empty(workspace.temp)
    for part in (workspace.artifacts, workspace.runs, workspace.logs, workspace.backups):
        part.mkdir(exist_ok=True)


def _open_mark(workspace: Workspace) -> Path:
    return workspace.folder / "workspace.open"


def _empty(folder: Path) -> None:
    disks.patiently(lambda: shutil.rmtree(folder) if folder.exists() else None)
    folder.mkdir()


def check(file: Path, sqlite: SqliteFiles = PLAIN, *, thorough: bool = False) -> None:
    """Raise `WorkspaceDamagedError` when SQLite finds a mistake in a database file.

    The quick check reads every page. The thorough one also compares every index with its table.
    """
    if not file.exists():
        raise WorkspaceDamagedError(f"The database file {file} is missing.")
    try:
        with closing(sqlite.connect(file, timeout=BUSY_TIMEOUT)) as connection:
            pragma = "integrity_check" if thorough else "quick_check"
            found = [row[0] for row in connection.execute(f"PRAGMA {pragma}(5)")]
    except sqlite.driver.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_CANTOPEN:
            raise StorageError(
                f"The file {file} cannot be opened: {error}.",
                next_step="Check that you may write to this folder, then try again.",
                code="core.cannot_open",
            ) from error
        raise WorkspaceDamagedError from error
    if found != ["ok"]:
        log.error("SQLite found mistakes in %s: %s", file, "; ".join(found))
        raise WorkspaceDamagedError


def _upgrade(
    workspace: Workspace,
    database: Database,
    modules: Sequence[ModuleInfo],
    sqlite: SqliteFiles,
) -> None:
    waiting = database.pending(modules)
    if not waiting:
        return
    names = ", ".join(module.name for module in waiting)
    is_new = not _has_tables(database)
    if is_new:
        database.migrate(modules)
        return
    log.info("Upgrading the tables of: %s", names)
    copy = back_up(workspace, sqlite, reason="upgrade")
    try:
        database.migrate(modules)
    except Exception as error:
        log.exception("The upgrade failed. Going back to the copy from before.")
        database.close()
        _put_back(workspace, copy.file)
        if isinstance(error, AppError):  # such as a full disk, which the user can solve
            raise
        raise UpgradeFailedError from error


def _has_tables(database: Database) -> bool:
    with database.engine.connect() as connection:
        return bool(sa.inspect(connection).get_table_names())


# --- Copies ------------------------------------------------------------------------------------------------


def back_up(workspace: Workspace, sqlite: SqliteFiles = PLAIN, *, reason: str) -> Backup:
    """Copy the database with SQLite's own backup function, also while it is in use.

    A plain copy of the file can miss changes that are still in the write-ahead log:
    https://www.sqlite.org/backup.html
    """
    size = workspace.database.stat().st_size
    disks.need_space(workspace.folder, size + disks.NEEDED_FREE)
    workspace.backups.mkdir(exist_ok=True)
    now = utc_now()
    file = workspace.backups / f"{now:%Y%m%dT%H%M%S}{now.microsecond // 1000:03d}Z-{reason}.db"
    part = file.with_suffix(".part")
    try:
        with (
            closing(sqlite.connect(workspace.database, timeout=BUSY_TIMEOUT)) as source,
            closing(sqlite.connect(part, timeout=BUSY_TIMEOUT)) as target,
        ):
            source.backup(target)
            # The copy is one file, without a log of its own.
            target.execute("PRAGMA journal_mode = DELETE")
        check(part, sqlite)
        disks.sync_file(part)
        disks.replace(part, file)
    except sqlite.driver.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_FULL:
            raise disks.DiskFullError(workspace.folder, size + disks.NEEDED_FREE) from error
        raise
    finally:
        disks.remove(part)
    _drop_old(workspace)
    return Backup(file, now, reason, file.stat().st_size)


def back_up_if_due(workspace: Workspace, sqlite: SqliteFiles = PLAIN) -> None:
    """Make the daily copy, unless the last one is younger than a day."""
    newest = next(iter(list_backups(workspace)), None)
    if utc_now() - (newest.made_at if newest else workspace.created_at) >= BACKUP_EVERY:
        back_up(workspace, sqlite, reason="daily")


def list_backups(workspace: Workspace) -> list[Backup]:
    """Return the copies, newest first."""
    found = []
    for file in workspace.backups.glob("*.db"):
        stamp, _, reason = file.stem.partition("-")
        try:
            made_at = datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
        except ValueError:
            continue
        found.append(Backup(file, made_at, reason, file.stat().st_size))
    return sorted(found, key=lambda backup: backup.made_at, reverse=True)


def _drop_old(workspace: Workspace) -> None:
    """Keep the newest copies, and always the last one from before an upgrade."""
    backups = list_backups(workspace)
    last_upgrade = next((backup for backup in backups if backup.reason == "upgrade"), None)
    for backup in backups[KEEP_BACKUPS:]:
        if backup != last_upgrade:
            disks.remove(backup.file)


def latest_good_backup(workspace: Workspace, sqlite: SqliteFiles = PLAIN) -> Backup:
    """Return the newest copy that this version can use, and that SQLite finds no mistake in. Raises
    `NoBackupError`.

    After a way back to an older app, the newest copies can come from the newer one."""
    for backup in list_backups(workspace):
        try:
            check(backup.file, sqlite, thorough=True)
            refuse_newer(_versions(backup.file, sqlite))
        except WorkspaceTooNewError:
            log.info("The copy %s is from a newer version.", backup.file.name)
            continue
        except StorageError:
            log.warning("The copy %s is damaged as well.", backup.file.name)
            continue
        return backup
    raise NoBackupError


def _versions(file: Path, sqlite: SqliteFiles) -> dict[str, set[str]]:
    """Read which tables a copy has, without the write-ahead log that `Database` would add to it."""
    with closing(sqlite.connect(file, timeout=BUSY_TIMEOUT)) as connection:
        names = [
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            if row[0].startswith(VERSION_TABLE)
        ]
        return {
            name.removeprefix(VERSION_TABLE): {
                row[0]
                for row in connection.execute(f'SELECT version_num FROM "{name}"')  # noqa: S608
            }
            for name in names
        }


def restore(workspace: Workspace, sqlite: SqliteFiles = PLAIN) -> Backup:
    """Go back to the latest good copy. The database as it is now is moved to `damaged/` and never deleted."""
    lock = FolderLock(workspace.folder / "workspace.lock")
    if not lock.take():
        raise WorkspaceInUseError(workspace.name)
    try:
        backup = latest_good_backup(workspace, sqlite)
        disks.need_space(workspace.folder, backup.size + disks.NEEDED_FREE)
        keep = workspace.folder / "damaged" / f"{utc_now():%Y%m%dT%H%M%SZ}-{new_id()[-6:]}"
        keep.mkdir(parents=True)
        for file in _database_files(workspace):
            if file.exists():
                disks.replace(file, keep / file.name)
        _put_back(workspace, backup.file)
        disks.remove(_open_mark(workspace))
        return backup
    finally:
        lock.release()


def _put_back(workspace: Workspace, copy: Path) -> None:
    new = workspace.folder / "workspace.db.new"
    shutil.copyfile(copy, new)
    disks.sync_file(new)
    # The log belongs to the old file. SQLite would mix it into the new one.
    for file in _database_files(workspace)[:0:-1]:
        disks.remove(file)
    disks.replace(new, workspace.database)


def _database_files(workspace: Workspace) -> list[Path]:
    """The database first, then its two helpers."""
    name = workspace.database.name
    return [workspace.folder / f"{name}{end}" for end in ("", "-wal", "-shm")]


# --- Moving ------------------------------------------------------------------------------------------------


def move(workspace: Workspace, target: Path, sqlite: SqliteFiles = PLAIN) -> Workspace:
    """Move a closed workspace to another folder, also on another disk.

    The new place has every file before the old one is given up. The old folder is then renamed, so that nobody
    opens it by mistake, and the user can delete it.
    """
    disks.check_folder(target)
    if target.is_relative_to(workspace.folder):
        raise InvalidError(
            "A workspace cannot move into itself.", next_step="Choose a folder outside of it."
        )
    if target.exists() and any(target.iterdir()):
        raise ConflictError(
            f"The folder {target} is not empty.",
            next_step="Choose an empty folder, or a new name.",
            code="core.folder_not_empty",
        )
    lock = FolderLock(workspace.folder / "workspace.lock")
    if not lock.take():
        raise WorkspaceInUseError(workspace.name)
    part = target.with_name(f"{target.name}.moving")
    try:
        files = [file for file in workspace.folder.rglob("*") if file.is_file()]
        disks.need_space(target, sum(f.stat().st_size for f in files) + disks.NEEDED_FREE)
        shutil.rmtree(part, ignore_errors=True)
        part.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(
                workspace.folder, part, ignore=shutil.ignore_patterns("workspace.lock", "temp")
            )
            check(part / workspace.database.name, sqlite, thorough=True)
            if target.exists():
                target.rmdir()
            disks.replace(part, target)
        except OSError as error:
            shutil.rmtree(part, ignore_errors=True)
            if disks.is_full(error):
                raise disks.DiskFullError(target) from error
            raise
    finally:
        lock.release()
    disks.remove(workspace.folder / "workspace.lock")
    old = workspace.folder.with_name(f"{workspace.folder.name} (moved {utc_now():%Y-%m-%dT%H%M%S})")
    disks.replace(workspace.folder, old)
    disks.replace(old / "workspace.json", old / "workspace.moved.json")
    return read(target)


# --- One engine at a time ------------------------------------------------------------------------------------


_LOCKED_BYTE = 1 << 30
"""Windows lets nobody read a byte that is locked. This one is far behind the end of the file, so a backup program,
a virus scanner or a search can still read the file. SQLite does the same."""


class FolderLock:
    """A lock on a file, which the operating system takes back when the process ends, however it ends."""

    def __init__(self, file: Path) -> None:
        self._file = file
        self._handle: IO[bytes] | None = None

    def take(self, patience: float | None = None) -> bool:
        """Return whether nobody else had the lock, or whoever had it let go within `patience` seconds."""
        until = time.monotonic() + (LET_GO_WITHIN if patience is None else patience)
        while not self._try():
            if time.monotonic() >= until:
                return False
            time.sleep(0.05)
        return True

    def _try(self) -> bool:
        handle = self._file.open("ab")
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(_LOCKED_BYTE)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        """Let go. Does nothing when the lock is not held."""
        if self._handle:
            self._handle.close()
            self._handle = None

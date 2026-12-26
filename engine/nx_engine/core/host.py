"""The running engine: which workspace is open, and the modules that work in it."""

from __future__ import annotations

import importlib
import json
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Literal

import sqlalchemy as sa

from .. import __version__
from . import (
    artifacts,
    backup_watch,
    bundle_files,
    db,
    disks,
    events,
    gateways,
    job_runner,
    jobs,
    registry,
    server,
)
from . import workspace as files
from .errors import AppError, ConflictError, NotAvailableError
from .ids import new_id
from .modules import ModuleInfo, in_start_order
from .settings import ServerSettings, Settings
from .types import utc_now
from .workspace import Backup, OpenWorkspace, Workspace, WorkspaceNotFoundError

if TYPE_CHECKING:
    from fastapi import FastAPI

    from .object_storage import RemoteStore
    from .telemetry import Telemetry

log = logging.getLogger(__name__)

FIRST_NAME = "My workspace"
UPKEEP_EVERY = 3600.0


@dataclass(frozen=True, slots=True)
class Known:
    """A workspace that this computer knows."""

    folder: Path
    workspace: Workspace | None
    """None when the folder is gone, or its `workspace.json` cannot be read."""


class Host:
    """Opens and closes workspaces, and starts and stops the modules with them."""

    def __init__(self, settings: Settings, modules: Sequence[ModuleInfo]) -> None:
        self._settings = settings
        self._modules = tuple(modules)
        self._list = settings.data_dir / "workspaces.json"
        self._lock = threading.RLock()
        self._opened: OpenWorkspace | None = None
        self._started: list[ModuleInfo] = []
        self._stop_upkeep = threading.Event()
        self._upkeep: threading.Thread | None = None
        self.hourly: list[Callable[[], object]] = []
        """What the modules added with `every_hour`."""
        self._runner: job_runner.JobRunner | None = None
        self._keeper = server.Keeper(self) if settings.server else None
        self._engine_lock: server.EngineLock | None = None
        self._store: RemoteStore | None = None
        self._backups: backup_watch.Watch | None = None
        self.telemetry: Telemetry | None = None
        """What a team server tells the tools of the customer."""
        if settings.server:
            self.telemetry = _telemetry(self, settings.server)
        self.since: datetime | None = None
        """When the workspace was opened."""
        self.problem: AppError | None = None
        """Why no workspace is open."""
        self.app: FastAPI | None = None
        """The API, so that a module can offer the same routes at a door of its own (#199)."""

    @property
    def workspace(self) -> Workspace | None:
        """The open workspace."""
        return self._opened.info if self._opened else None

    @property
    def modules(self) -> tuple[ModuleInfo, ...]:
        """The modules that are switched on."""
        return self._modules

    @property
    def is_server(self) -> bool:
        """Whether this is a team server, and not the desktop app."""
        return self._settings.server is not None

    @property
    def server(self) -> ServerSettings | None:
        """What the admin of a team server decided, or None in the desktop app."""
        return self._settings.server

    @property
    def bundle(self) -> bundle_files.Contents:
        """The models and packs that came with the bundle for a network without internet (E02.4)."""
        return bundle_files.there(self._settings.data_dir)

    @property
    def mode(self) -> Literal["desktop", "server"]:
        """`server` when each person signs in. With one token for all, there is one user, as in the desktop app."""
        there = self._settings.server
        return "server" if there and there.sign_in else "desktop"

    # --- Start and stop ---

    def start(self) -> None:
        """Open the workspace that was used last, or make the first one, unless the app wants to ask for it.

        When it cannot be opened, the engine still runs, so that the app can explain why and offer a way out.
        """
        # Without this, a request before the first workspace is open would not learn why it is not.
        self._use_registry()
        if self.telemetry:
            self.telemetry.start()
        if self._keeper:
            self._keeper.start()
            return
        folders = self._folders()
        try:
            if folders:
                self.open(folders[0])
            elif self._settings.first_workspace == "ask":
                raise NoWorkspaceYetError
            else:
                self._create(FIRST_NAME)
        except AppError as error:
            if self.problem is None:
                self.problem = error
                db.use(None, reason=error)
            log.warning("No workspace is open: %s", error.detail)

    def open(self, folder: Path) -> Workspace:
        """Close the open workspace, and open the one in this folder."""
        with self._lock:
            if self._opened and self._opened.info.folder == folder:
                return self._opened.info
            self._refuse_while_working()
            if self._opened or folder not in self._folders():
                files.read(
                    folder
                )  # A wrong folder changes nothing: not the open workspace, and not the list.
            self.close()
            try:
                url = self._settings.database_url
                opened = files.open_workspace(
                    folder,
                    self._modules,
                    server=sa.make_url(url) if url else None,
                    unlock=self._unlock,
                )
            except AppError as error:
                self.problem = error
                self._remember(folder)
                db.use(None, reason=error)
                raise
            self._remember(folder)
            self._run(opened, artifacts.FolderStore(opened.info.artifacts))
            return opened.info

    def _run(self, opened: OpenWorkspace, store: artifacts.Store) -> None:
        """Start everything that works in an open workspace."""
        self._opened = opened
        self.problem = None
        db.use(opened.database)
        info = opened.info
        events.open_hub()
        artifacts.open_store(
            store, info.temp / "incoming", is_separate=self._settings.server is not None
        )
        self._use_registry()
        names = [module.name for module in self._modules]
        self.since = utc_now()
        try:
            held = self.is_server and server.is_on_hold()
            self._runner = job_runner.JobRunner(self._settings, info, names, held=held)
            jobs.use(self._runner)
            if self.server and self.telemetry:
                gateways.open_door(
                    self.server.gateways, self.telemetry.entries, is_used="router" in names
                )
            self.hourly.clear()
            self._started = _start(self._modules)
            self._runner.start()
        except Exception as error:
            self.close()
            self.problem = PartFailedError()
            db.use(None, reason=self.problem)
            raise self.problem from error
        self._stop_upkeep = threading.Event()
        self._upkeep = threading.Thread(
            target=_look_after,
            args=(opened, self._modules, tuple(self.hourly), self._stop_upkeep),
            name="upkeep",
            daemon=True,
        )
        self._upkeep.start()
        if self.is_server:
            if self.server and not self.server.has_bundle:
                bundle_files.forget(self._settings.data_dir)
            self._backups = backup_watch.Watch()
            self._backups.start()

    def _use_registry(self) -> None:
        names = [module.name for module in self._modules]
        registry.use(registry.Registry(names, allow_fakes=self._settings.allow_fakes))

    def stop(self) -> None:
        """Close everything. Called when the engine ends."""
        if self._keeper:
            self._keeper.stop()
        self.close()
        if self.telemetry:
            self.telemetry.stop()

    def leave(self) -> None:
        """Close the workspace because the user asked for it. The app then shows the list of workspaces."""
        with self._lock:
            self._refuse_while_working()
            self.close()
            self.problem = NoWorkspaceYetError()
            db.use(None, reason=self.problem)

    def close(self) -> None:
        """Stop the modules and close the workspace."""
        with self._lock:
            if self._opened is None:
                return
            self._stop_upkeep.set()
            if self._backups:
                self._backups.stop()
                self._backups = None
            if self._runner:
                self._runner.close()  # before the modules, because jobs call them until the end
            jobs.use(None)
            self._runner = None
            _stop(self._started)
            # A test may have put a stand-in in the place of a part. The part itself then still runs.
            replaced = registry.current().put_back()
            _stop([module for module in self._started if module.name in replaced])
            gateways.close_door()
            use_log(None)
            self._started = []
            if self._upkeep and self._upkeep.is_alive():
                self._upkeep.join()
            events.close_hub()
            artifacts.close_store()
            db.use(None)
            self._opened.close()
            self._opened = None
            self._engine_lock = self._store = None

    # --- The team server ---

    def look_at_server(self) -> None:
        """Open the server when it is not open yet, and check that its database and storage still answer."""
        with self._lock:
            if self._opened is None:
                try:
                    opened, store, lock = server.open_server(self._settings, self._modules)
                except AppError as error:
                    self.problem = error
                    db.use(None, reason=error)
                    raise
                self._engine_lock, self._store = lock, store
                self._run(opened, store)
                log.info("The server is ready")
                return
            lock_of_mine, database = self._engine_lock, self._opened.database
        assert lock_of_mine and self._store
        with server.explained():
            if not lock_of_mine.is_held():
                try:
                    lock_of_mine.take()
                except server.OtherEngineError:
                    # The connection was gone for a while, and another engine took over.
                    self.close()
                    raise
            with database.read_session() as session:
                session.execute(sa.text("SELECT 1"))
        self._store.check()

    def end_hold(self) -> None:
        """Let a restored server start its work. The admin has made sure that the old one is off."""
        if self._runner and self._runner.is_held:
            server.end_hold()
            self._runner.end_hold()
            note("core.hold_ended", "server", workspace().id)
            if self._backups:
                self._backups.wake()

    def not_ready(self) -> AppError | None:
        """Say why a team server cannot answer requests now, or return None."""
        return self._keeper.not_ready() if self._keeper else self.problem

    def _refuse_while_working(self) -> None:
        """Do not close a workspace under a job that would lose its work. Raises `WorkspaceBusyError`."""
        if self._runner and (titles := self._runner.would_be_lost()):
            raise WorkspaceBusyError(titles)

    def _unlock(self, folder: Path, *, damaged: bool = False) -> db.SqliteFiles:
        """Ask the module that keeps the key (`security`) how to open the database in this folder.

        With `damaged` it only looks for the key, because the database will be replaced by a copy.
        """
        for module in self._modules:
            if unlock := getattr(_service_of(module), "unlock_database", None):
                opened: db.SqliteFiles = unlock(folder, damaged=damaged)
                return opened
        return db.PLAIN

    # --- Workspaces ---

    def known(self) -> list[Known]:
        """Return the workspaces of this computer, the one that was used last first."""
        if self.is_server:
            return [Known(self.workspace.folder, self.workspace)] if self.workspace else []
        found = []
        for folder in self._folders():
            try:
                found.append(Known(folder, files.read(folder)))
            except AppError:
                found.append(Known(folder, None))
        return found

    def find(self, workspace_id: str) -> Workspace:
        """Return a known workspace. Raises `WorkspaceNotFoundError`."""
        for known in self.known():
            if known.workspace and known.workspace.id == workspace_id:
                return known.workspace
        raise WorkspaceNotFoundError

    def create(self, name: str, folder: Path | None = None) -> Workspace:
        """Make a new workspace and open it. Without a folder it goes to the app's own data folder."""
        created = self._create(name, folder)
        note("core.workspace_created", "workspace", created.id)
        return created

    def _create(self, name: str, folder: Path | None = None) -> Workspace:
        folder = folder or self._settings.data_dir / "workspaces" / new_id()
        files.create(folder, name)
        return self.open(folder)

    def rename(self, workspace_id: str, name: str) -> Workspace:
        """Give a workspace another name."""
        with self._lock:
            if self._opened and self._opened.info.id == workspace_id:
                self._opened.rename(name)
                note("core.workspace_renamed", "workspace", workspace_id)
                return self._opened.info
            return files.rename(self.find(workspace_id), name)

    def forget(self, folder: Path) -> None:
        """Take a workspace off the list. Its files stay."""
        with self._lock:
            if self._opened and self._opened.info.folder == folder:
                raise ConflictError(
                    "The open workspace cannot be taken off the list.",
                    next_step="Open another workspace first.",
                    code="core.workspace_open",
                )
            self._save([known for known in self._folders() if known != folder])

    def move(self, workspace_id: str, target: Path) -> Workspace:
        """Move a workspace to another folder. If it was open, it is open again afterwards."""
        with self._lock:
            workspace = self.find(workspace_id)
            was_open = self._opened is not None and self._opened.info.id == workspace_id
            if was_open:
                self._refuse_while_working()
                self.close()
            try:
                files.move(workspace, target, self._unlock(workspace.folder))
            except AppError:
                if was_open:
                    self.open(workspace.folder)
                raise
            self._save([target, *(known for known in self._folders() if known != workspace.folder)])
            if was_open or self._opened is None:
                moved = self.open(target)
                note("core.workspace_moved", "workspace", workspace_id)
                return moved
            return files.read(target)

    def back_up(self) -> Backup:
        """Copy the database of the open workspace now. The copy belongs to the caller, who removes it."""
        with self._lock:
            if self._opened is None:
                raise self.problem or NoWorkspaceYetError()
            return files.back_up(self._opened.info, self._opened.sqlite, reason="taken")

    def restore(self, workspace_id: str) -> Backup:
        """Go back to the latest good copy of a workspace, and open it. The damaged file is kept."""
        with self._lock:
            workspace = self.find(workspace_id)
            if self._opened and self._opened.info.id == workspace_id:
                self.close()
            backup = files.restore(workspace, self._unlock(workspace.folder, damaged=True))
            self.open(workspace.folder)
            note("core.workspace_restored", "workspace", workspace_id)
            return backup

    # --- The list of folders ---

    def _folders(self) -> list[Path]:
        """The folders on the list, and any in the usual place that are not on it."""
        try:
            data = json.loads(self._list.read_text(encoding="utf-8"))
            listed = [Path(folder) for folder in data["folders"]]
        except (OSError, ValueError, KeyError, TypeError):
            listed = []
        usual = sorted((self._settings.data_dir / "workspaces").glob("*/workspace.json"))
        return listed + [file.parent for file in usual if file.parent not in listed]

    def _remember(self, folder: Path) -> None:
        self._save([folder, *(known for known in self._folders() if known != folder)])

    def _save(self, folders: list[Path]) -> None:
        self._list.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"folders": [str(folder) for folder in folders]}, ensure_ascii=False)
        disks.write_safely(self._list, text.encode())


def every_hour(task: Callable[[], object]) -> None:
    """Do something small once the workspace is open, and then every hour until it closes. Call it in `start()` of
    your `service.py`. The tasks run one after the other, and one that fails is tried again an hour later."""
    current().hourly.append(task)


def _look_after(
    opened: OpenWorkspace,
    modules: tuple[ModuleInfo, ...],
    more: tuple[Callable[[], object], ...],
    stop: threading.Event,
) -> None:
    """Make the daily copy, remove unused files, and note what is gone. Now, and then every hour."""
    tasks: list[Callable[[], object]] = [
        artifacts.look_for_missing,
        artifacts.clean_up,
        events.forget_old,
        lambda: _name_missing_indexes(opened, modules),
        *more,
    ]
    if opened.database.file:
        tasks.insert(0, lambda: files.back_up_if_due(opened.info, opened.sqlite))
    while True:
        for task in tasks:
            if stop.is_set():
                return
            try:
                task()
            except Exception:
                log.exception(
                    "A daily task of the workspace failed. The app tries again in an hour."
                )
        if stop.wait(UPKEEP_EVERY):
            return


def _name_missing_indexes(opened: OpenWorkspace, modules: tuple[ModuleInfo, ...]) -> None:
    for index in opened.database.missing_indexes(modules):
        log.warning(
            "The database has no index %s on %s (%s), so parts of the app can be slow.",
            index.name,
            index.table,
            ", ".join(index.columns),
        )


class NoWorkspaceYetError(NotAvailableError):
    """The app was started for the first time, and asks the user where the first workspace goes."""

    code = "core.no_workspace"
    title = "There is no workspace yet"

    def __init__(self) -> None:
        super().__init__(
            "This computer has no workspace yet.",
            next_step="Choose a name and a folder for the first one.",
        )


class WorkspaceBusyError(ConflictError):
    """A job in the open workspace would lose its work."""

    code = "core.workspace_busy"
    title = "Something is still running"

    def __init__(self, titles: Sequence[str]) -> None:
        super().__init__(
            f"This would stop what is running now: {', '.join(titles)}. It cannot go on from the same place later.",
            next_step="Wait until it has finished, or cancel it first.",
        )


# --- Modules -----------------------------------------------------------------------------------------------


class PartFailedError(NotAvailableError):
    """A part that the app cannot do without did not start."""

    code = "core.part_failed"
    title = "The workspace could not be opened"

    def __init__(self) -> None:
        super().__init__(
            "A part of the app that keeps your work safe could not start, so the workspace was closed again.",
            next_step="Start the app again. If it happens again, create a diagnostics file for support.",
        )


def _telemetry(host: Host, settings: ServerSettings) -> Telemetry:
    # Only a team server has these libraries.
    from .server_figures import of
    from .telemetry import Telemetry

    made = Telemetry(
        settings.telemetry,
        installation=settings.installation,
        version=__version__,
        certificate=settings.tls_dir,
    )
    made.watch(*of(host))
    return made


def _start(modules: Sequence[ModuleInfo]) -> list[ModuleInfo]:
    """Call `start()` in each module's `service.py` that has one. The modules it depends on come first.

    A module with `REQUIRED = True` in its `service.py` starts before all others, and an error in it stops the
    app. An error in another module is logged, and the app goes on without that part.
    """
    services = {module.name: _service_of(module) for module in modules}
    ordered = in_start_order(modules)
    required = [module for module in ordered if getattr(services[module.name], "REQUIRED", False)]
    started: list[ModuleInfo] = []
    for module in [*required, *(module for module in ordered if module not in required)]:
        try:
            if start := getattr(services[module.name], "start", None):
                start()
            started.append(module)
        except Exception:
            if module in required:
                _stop(started)
                raise
            log.exception("The part `%s` could not start. The others go on.", module.name)
    return started


def _stop(started: list[ModuleInfo]) -> None:
    """Call `stop()` in the reverse order."""
    for module in reversed(started):
        try:
            if stop := getattr(_service_of(module), "stop", None):
                stop()
        except Exception:
            log.exception("The part `%s` could not stop cleanly.", module.name)


def _service_of(module: ModuleInfo) -> ModuleType:
    return importlib.import_module(f"{module.package}.service")


# --- The activity log ----------------------------------------------------------------------------------------

_record: Callable[[str, str, str], object] | None = None


def use_log(record: Callable[[str, str, str], object] | None) -> None:
    """Let changes to workspaces show up in the activity log. `security` calls this when it starts.

    `record` gets the action, the kind of object and its ID.
    """
    global _record
    _record = record


def note(action: str, object_type: str, object_id: str) -> None:
    """Write to the activity log of the open workspace. The log of a closed one is closed as well."""
    if _record:
        _record(action, object_type, object_id)


# --- The engine of this process ------------------------------------------------------------------------------

_current: Host | None = None


def use(host: Host | None) -> None:
    """Make this the host that `workspace()` asks. Called at start."""
    global _current
    _current = host


def current() -> Host:
    """Return the host of this engine."""
    if _current is None:
        raise NotAvailableError(
            "The engine is not running.", next_step="Start the app.", code="core.not_running"
        )
    return _current


def workspace() -> Workspace:
    """Return the open workspace with its ID, name and folders. Raises when none is open."""
    host = current()
    if host.workspace is None:
        db.current()  # says why
        raise AssertionError("a database is open without a workspace")
    return host.workspace


def packs_dir() -> Path:
    """Return the folder for add-on packs, which all workspaces of this computer share."""
    folder = current()._settings.data_dir / "packs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def runs_dir() -> Path:
    """Return the folder for the files of training runs in the open workspace."""
    return workspace().runs

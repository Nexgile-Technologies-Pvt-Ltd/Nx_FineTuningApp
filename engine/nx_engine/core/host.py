"""The running engine: which workspace is open, and the modules that work in it."""

from __future__ import annotations

import importlib
import json
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import sqlalchemy as sa

from . import artifacts, db, disks, registry
from . import workspace as files
from .errors import AppError, ConflictError, NotAvailableError
from .ids import new_id
from .modules import ModuleInfo, in_start_order
from .settings import Settings
from .workspace import Backup, OpenWorkspace, Workspace, WorkspaceNotFoundError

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
        self.problem: AppError | None = None
        """Why no workspace is open."""

    @property
    def workspace(self) -> Workspace | None:
        """The open workspace."""
        return self._opened.info if self._opened else None

    # --- Start and stop ---

    def start(self) -> None:
        """Open the workspace that was used last, or make the first one.

        When it cannot be opened, the engine still runs, so that the app can explain why and offer a way out.
        """
        folders = self._folders()
        try:
            if folders:
                self.open(folders[0])
            else:
                self._create(FIRST_NAME)
        except AppError as error:
            log.warning("No workspace is open: %s", error.detail)

    def open(self, folder: Path) -> Workspace:
        """Close the open workspace, and open the one in this folder."""
        with self._lock:
            if self._opened and self._opened.info.folder == folder:
                return self._opened.info
            self.close()
            try:
                url = self._settings.database_url
                self._opened = files.open_workspace(
                    folder, self._modules, server=sa.make_url(url) if url else None
                )
            except AppError as error:
                self.problem = error
                self._remember(folder)
                db.use(None, reason=error)
                raise
            self.problem = None
            self._remember(folder)
            db.use(self._opened.database)
            info = self._opened.info
            artifacts.open_store(artifacts.FolderStore(info.artifacts), info.temp / "incoming")
            registry.use(
                registry.Registry(
                    [module.name for module in self._modules],
                    allow_fakes=self._settings.allow_fakes,
                )
            )
            try:
                self._started = _start(self._modules)
            except Exception as error:
                self.close()
                self.problem = PartFailedError()
                db.use(None, reason=self.problem)
                raise self.problem from error
            self._stop_upkeep = threading.Event()
            self._upkeep = threading.Thread(
                target=_look_after,
                args=(self._opened, self._stop_upkeep),
                name="upkeep",
                daemon=True,
            )
            self._upkeep.start()
            return self._opened.info

    def close(self) -> None:
        """Stop the modules and close the workspace."""
        with self._lock:
            if self._opened is None:
                return
            self._stop_upkeep.set()
            _stop(self._started)
            use_log(None)
            self._started = []
            if self._upkeep and self._upkeep.is_alive():
                self._upkeep.join()
            artifacts.close_store()
            db.use(None)
            self._opened.close()
            self._opened = None

    # --- Workspaces ---

    def known(self) -> list[Known]:
        """Return the workspaces of this computer, the one that was used last first."""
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
        _note("core.workspace_created", created)
        return created

    def _create(self, name: str, folder: Path | None = None) -> Workspace:
        folder = folder or self._settings.data_dir / "workspaces" / new_id()
        try:
            files.create(folder, name)
        except AppError as error:
            if self._opened is None:
                self.problem = error
                db.use(None, reason=error)
            raise
        return self.open(folder)

    def rename(self, workspace_id: str, name: str) -> Workspace:
        """Give a workspace another name."""
        with self._lock:
            if self._opened and self._opened.info.id == workspace_id:
                self._opened.rename(name)
                _note("core.workspace_renamed", self._opened.info)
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
                self.close()
            try:
                files.move(workspace, target)
            except AppError:
                if was_open:
                    self.open(workspace.folder)
                raise
            self._save([target, *(known for known in self._folders() if known != workspace.folder)])
            if was_open or self._opened is None:
                moved = self.open(target)
                _note("core.workspace_moved", moved)
                return moved
            return files.read(target)

    def restore(self, workspace_id: str) -> Backup:
        """Go back to the latest good copy of a workspace, and open it. The damaged file is kept."""
        with self._lock:
            workspace = self.find(workspace_id)
            if self._opened and self._opened.info.id == workspace_id:
                self.close()
            backup = files.restore(workspace)
            _note("core.workspace_restored", self.open(workspace.folder))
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


def _look_after(opened: OpenWorkspace, stop: threading.Event) -> None:
    """Make the daily copy, remove unused files, and note which files are gone. Now, and then every hour."""
    tasks: list[Callable[[], object]] = [artifacts.look_for_missing, artifacts.clean_up]
    if opened.database.file:
        tasks.insert(0, lambda: files.back_up_if_due(opened.info))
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


def _note(action: str, changed: Workspace) -> None:
    """Write to the log of the open workspace. The log of a closed one is closed as well."""
    if _record:
        _record(action, "workspace", changed.id)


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

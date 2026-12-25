"""Puts the parts of `security` together for the open workspace."""

from __future__ import annotations

import logging
import threading
from collections.abc import Collection
from pathlib import Path
from typing import Any

from starlette.types import ASGIApp

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import (
    Audit,
    BackupKey,
    Egress,
    EncryptionMissingError,
    Identity,
    Retention,
    Secrets,
    Security,
    SecurityError,
    WorkspaceDamagedError,
)
from nx_engine.core import artifacts, db, host, jobs, outside, registry, web
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.ids import new_id
from nx_engine.core.modules import all_modules
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.last_seen import LastSeen
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.console import service as console
from nx_engine.modules.security.courier import Courier
from nx_engine.modules.security.egress import guard
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.encryption import server_key
from nx_engine.modules.security.encryption.keys import WorkspaceKey
from nx_engine.modules.security.encryption.workspace import (
    PRIVATE,
    Files,
    Unlocked,
    WorkspaceKeeper,
)
from nx_engine.modules.security.identity import gate, job_caller, separation, who
from nx_engine.modules.security.identity.service import IdentityService
from nx_engine.modules.security.log_export.service import LogExport
from nx_engine.modules.security.models import Sessions, SettingRow
from nx_engine.modules.security.retention import guard as hold_guard
from nx_engine.modules.security.retention.holds import Blocks
from nx_engine.modules.security.retention.service import RetentionService
from nx_engine.modules.security.scanner.service import FileScanner
from nx_engine.modules.security.secret_store.base import OsStore
from nx_engine.modules.security.secret_store.listed import DatabaseList
from nx_engine.modules.security.secret_store.masking import Masker, mask_logs
from nx_engine.modules.security.secret_store.select import choose_store
from nx_engine.modules.security.secret_store.server import NoServerStore, ServerStore
from nx_engine.modules.security.secret_store.service import SecretService
from nx_engine.modules.security.vault.service import Vaults

_log = logging.getLogger(__name__)

WORKSPACE_ID = "workspace.id"
LOOK_FOR_OLD_DATA = 600.0
"""Seconds between two looks whether a day has passed since the last round (proposed)."""

_masker = Masker()
"""One for the whole process, because the logs are."""


class SecurityService:
    """Implements `nx_engine.contracts.security.Security`, and has what the own screens need."""

    def __init__(
        self,
        sessions: Sessions,
        *,
        notes_folder: Path,
        store: OsStore,
        files: Files | None = None,
    ) -> None:
        self.workspace_id = _workspace_id(sessions)
        self.audit = AuditService(sessions, who.current, who.mark)
        self.egress = EgressService(sessions=sessions, audit=self.audit)
        self.secrets = SecretService(
            workspace_id=self.workspace_id,
            store=store,
            listed=DatabaseList(sessions),
            audit=self.audit,
            masker=_masker,
        )
        self.last_seen = LastSeen(
            notes_folder / "activity-log-last-seen.json", self.workspace_id, self.audit
        )
        self.alerts = Alerts(sessions, self.audit, self.secrets, self.egress)
        self.vaults = Vaults(sessions, self.audit, self.secrets, self.egress, self.alerts)
        self.secrets.vaults = self.vaults
        self.identity = IdentityService(
            sessions, self.audit, self.secrets, self.egress, self.alerts
        )
        self.log_export = LogExport(sessions, self.audit, self.secrets, self.egress, self.alerts)
        self.retention = RetentionService(
            sessions, self.audit, self.alerts, self.log_export.safe_to_remove
        )
        self._files = files
        self.encrypts_stored_files = files is not None
        self.scanner = FileScanner(self.audit)

    @property
    def is_encrypted(self) -> bool:
        return self._files is not None

    @property
    def files(self) -> Files:
        """Without encryption no file is written, and no plain one takes its place (NFR-7)."""
        if self._files is None:
            raise EncryptionMissingError("This workspace was opened without encryption.")
        return self._files

    def key_for_backup(self) -> BackupKey:
        return keeper().key_for_backup()


_lock = threading.Lock()
_open: tuple[db.Database, SecurityService] | None = None
_keeper: WorkspaceKeeper | None = None
_known_keys: dict[bytes, WorkspaceKey] = {}
_logs_are_masked = False
_couriers: list[Courier] = []

REQUIRED = True
"""The engine does not run without this module, and starts it before the others (NFR-7)."""


def create(contract: type[Any] = Security) -> Any:
    """Return the implementation of `contract`: `Security`, or one of its parts.

    All of them belong to one service, because a secret "for this session" lives in it."""
    service = for_workspace()
    parts: dict[type[Any], Any] = {
        Audit: service.audit,
        Secrets: service.secrets,
        Egress: service.egress,
        Identity: service.identity,
        Retention: service.retention,
    }
    return parts.get(contract, service)


class Gate(gate.Gate):
    """The core puts this in front of the whole app of the team server."""

    def __init__(self, app: ASGIApp, *, always_open: Collection[str] = ()) -> None:
        super().__init__(app, identity=lambda: for_workspace().identity, always_open=always_open)


def unlock_database(folder: Path, *, damaged: bool = False) -> Unlocked:
    """The core calls this before it opens the database in this folder (DSK-12).

    It makes the key of a new workspace, encrypts a database that is not encrypted yet, and
    raises when the user has to do something first. Then the routes under `/workspace-key`
    help. `damaged` is for going back to a copy, when the database itself cannot be read."""
    global _keeper
    with _lock:
        if _keeper is None or _keeper.folder != folder:
            _keeper = WorkspaceKeeper(folder, choose_store(), _masker, _known_keys)
        keeper = _keeper
    try:
        return keeper.unlock(damaged=damaged)
    except WorkspaceDamagedError as error:
        raise db.WorkspaceDamagedError(error.detail) from error
    except SecurityError as error:
        raise NotAvailableError(error.detail, next_step=error.next_step, code=error.code) from error


def keeper() -> WorkspaceKeeper:
    """The key of the workspace that is open, or that could not be opened."""
    if _keeper is None:
        db.current()  # says why no workspace is open
        raise EncryptionMissingError("This workspace was opened without encryption.")
    return _keeper


def for_workspace() -> SecurityService:
    """The one service of the workspace that is open now."""
    global _open
    database = db.current()
    with _lock:
        if _open is None or _open[0] is not database:
            # The note of the last entry is outside the folder of the workspace, so that a
            # restored folder does not bring its own.
            folder = host.workspace().folder
            hold_guard.protect(database.engine)
            store, files = (
                _of_the_server(database, folder) if host.current().is_server else _of_here(folder)
            )
            service = SecurityService(
                database, notes_folder=folder.parent, store=store, files=files
            )
            _open = (database, service)
        return _open[1]


def _of_here(folder: Path) -> tuple[OsStore, Files | None]:
    """Where the secrets of the desktop app go, and what encrypts its files."""
    unlocked = _keeper.unlocked if _keeper and _keeper.folder == folder else None
    return (
        _keeper.store if _keeper else choose_store(),
        unlocked.files if unlocked else None,
    )


def _of_the_server(sessions: Sessions, folder: Path) -> tuple[OsStore, Files | None]:
    """The same for a team server. Without a key both say no."""
    audit = AuditService(sessions, who.current, who.mark)
    key = server_key.open_key(sessions, audit, server_key.from_file())
    if key is None:
        _log.warning(
            "This server has no key (`%s`). It saves no secrets, and does not write files that have "
            "to be encrypted.", server_key.NAME,
        )  # fmt: skip
        return NoServerStore(), None
    return ServerStore(sessions, key), Files(key.derive("files"), folder / PRIVATE)


def start() -> None:
    """Call this when the workspace is open, before any other module does something. If it
    raises, the engine must not go on (NFR-7)."""
    global _logs_are_masked
    if not _logs_are_masked:
        mask_logs(_masker)
        _logs_are_masked = True
    web.use_mask(_masker.mask)
    if who.on_server():
        separation.set_up(db.current(), all_modules())
        jobs.use_caller(job_caller.read, job_caller.act_as)
    service = for_workspace()
    host.use_log(service.audit.record)
    service.egress.protect_this_process()
    # Both stay until the process ends, so that a server can open its database again.
    outside.use_permit(guard.permit)
    service.last_seen.compare()
    if service.is_encrypted:
        if host.current().is_server:
            service.encrypts_stored_files = server_key.encrypts_stored_files(db.current())
        artifacts.use_cipher(service.files if service.encrypts_stored_files else None)
    while _keeper and _keeper.news:
        service.audit.record(_keeper.news[0], "workspace", service.workspace_id)
        del _keeper.news[0]
    console.start()
    retention = service.retention
    accounts, vaults = service.identity.service_accounts, service.vaults

    def forget_project(project_id: str) -> None:
        retention.forget_project(project_id)
        accounts.forget_project(project_id)
        vaults.forget_project(project_id)

    registry.get(Projects).register(Blocks(retention.holds, forget_project))
    _start_couriers(service)


def stop() -> None:
    """Call this before the workspace closes."""
    global _open, _keeper
    console.forget()
    if _open:
        _open[1].retention.stop()
    while _couriers:
        _couriers.pop().stop()
    artifacts.use_cipher(None)
    jobs.use_caller(None)
    with _lock:
        opened, _open = _open, None
        _keeper = None
    if opened:
        opened[1].last_seen.save()


def _start_couriers(service: SecurityService) -> None:
    """One sends the alerts and ends the emergency access, one sends the activity log, and one deletes what
    is too old. So a SIEM that hangs does not hold up an alert."""
    emergency, alerts, log_export = service.identity.emergency, service.alerts, service.log_export

    def look_after_people() -> bool:
        still_runs = emergency.end_due()
        return alerts.send_due() or still_runs

    people = Courier("security-alerts", look_after_people)
    entries = Courier("security-log-export", log_export.send_all)

    def look_after_the_old() -> bool:
        if who.on_server():
            service.identity.service_accounts.look_for_owners()
        return service.retention.work()

    old_data = Courier("security-time-limits", look_after_the_old, every=LOOK_FOR_OLD_DATA)
    alerts.wake, log_export.wake = people.wake, entries.wake
    for courier in (people, entries, old_data):
        courier.start()
        _couriers.append(courier)


def _workspace_id(sessions: Sessions) -> str:
    """Keeps the secrets of two workspaces on one computer apart."""
    with sessions.read_session() as session:
        if row := session.get(SettingRow, WORKSPACE_ID):
            return row.value
    with sessions.session() as session:
        row = session.get(SettingRow, WORKSPACE_ID) or SettingRow(name=WORKSPACE_ID, value=new_id())
        session.add(row)
        return row.value

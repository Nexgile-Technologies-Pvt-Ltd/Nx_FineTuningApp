"""Puts the parts of `security` together for the open workspace."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from nx_engine.contracts.security import Audit, Egress, Secrets, Security
from nx_engine.core import db, host, web
from nx_engine.core.ids import new_id
from nx_engine.modules.security.audit.last_seen import LastSeen
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.models import Sessions, SettingRow
from nx_engine.modules.security.secret_store.base import OsStore
from nx_engine.modules.security.secret_store.listed import DatabaseList
from nx_engine.modules.security.secret_store.masking import Masker, mask_logs
from nx_engine.modules.security.secret_store.select import choose_store
from nx_engine.modules.security.secret_store.service import SecretService

_log = logging.getLogger(__name__)

WORKSPACE_ID = "workspace.id"

_masker = Masker()
"""One for the whole process, because the logs are."""


class SecurityService:
    """Implements `nx_engine.contracts.security.Security`, and has what the own screens need."""

    def __init__(self, sessions: Sessions, *, notes_folder: Path, store: OsStore) -> None:
        self.workspace_id = _workspace_id(sessions)
        self.audit = AuditService(sessions)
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


_lock = threading.Lock()
_open: tuple[db.Database, SecurityService] | None = None
_logs_are_masked = False

REQUIRED = True
"""The engine does not run without this module, and starts it before the others (NFR-7)."""


def create(contract: type[Any] = Security) -> Any:
    """Return the implementation of `contract`: `Security`, `Audit`, `Secrets` or `Egress`.

    All of them belong to one service, because a secret "for this session" lives in it."""
    service = for_workspace()
    parts: dict[type[Any], Any] = {
        Audit: service.audit,
        Secrets: service.secrets,
        Egress: service.egress,
    }
    return parts.get(contract, service)


def for_workspace() -> SecurityService:
    """The one service of the workspace that is open now."""
    global _open
    database = db.current()
    with _lock:
        if _open is None or _open[0] is not database:
            # The note of the last entry is outside the folder of the workspace, so that a
            # restored folder does not bring its own.
            folder = host.workspace().folder.parent
            _open = (database, SecurityService(database, notes_folder=folder, store=choose_store()))
        return _open[1]


def start() -> None:
    """Call this when the workspace is open, before any other module does something. If it
    raises, the engine must not go on (NFR-7)."""
    global _logs_are_masked
    if not _logs_are_masked:
        mask_logs(_masker)
        _logs_are_masked = True
    web.use_mask(_masker.mask)
    service = for_workspace()
    host.use_log(service.audit.record)
    service.egress.protect_this_process()
    service.last_seen.compare()


def stop() -> None:
    """Call this before the workspace closes."""
    global _open
    with _lock:
        opened, _open = _open, None
    if opened:
        opened[1].last_seen.save()


def _workspace_id(sessions: Sessions) -> str:
    """Keeps the secrets of two workspaces on one computer apart."""
    with sessions.read_session() as session:
        if row := session.get(SettingRow, WORKSPACE_ID):
            return row.value
    with sessions.session() as session:
        row = session.get(SettingRow, WORKSPACE_ID) or SettingRow(name=WORKSPACE_ID, value=new_id())
        session.add(row)
        return row.value

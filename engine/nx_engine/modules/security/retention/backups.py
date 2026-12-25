"""What stays in backups after a deletion, and until when. The certificate says it (ADM-10)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from nx_engine.core import backup_watch, host, workspace
from nx_engine.core.backup_place import BackupsOffError, Head
from nx_engine.core.errors import AppError
from nx_engine.modules.security.identity import who

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class InBackups:
    says: str
    count: int | None
    """None: the app does not know."""
    until: datetime | None
    """When the last of them goes. None: nobody knows the day, and `says` tells why."""


def in_backups(now: datetime) -> InBackups:
    """Every backup from before the deletion can hold what was deleted."""
    try:
        return _of_server(now) if who.on_server() else _of_computer()
    except BackupsOffError:
        return InBackups(
            says="This server makes no backups by itself. Ask whoever runs it about copies that they "
            "make in another way.",
            count=None,
            until=None,
        )
    except (AppError, OSError) as error:
        _log.warning("The backups cannot be listed (%s).", type(error).__name__)
        return InBackups(
            says="The app could not look into the place for backups, so it does not know how many still "
            "hold this data. Look at the backups under Health.",
            count=None,
            until=None,
        )


def _of_server(now: datetime) -> InBackups:
    heads, holds = backup_watch.with_place(lambda place: (place.heads(), place.holds()))
    old = [head for head in heads if head.snapshot_at <= now]
    if not old:
        return InBackups(says="No backup of this server holds it.", count=0, until=now)
    kept = [head for head in old if head.id in holds]
    until = max(head.expires_at for head in old)
    says = (
        f"{_backups(old)} of this server can still hold it. The last one goes on {until:%d %B %Y}, if a "
        "newer complete backup exists then."
    )
    if kept:
        says += f" Somebody has put a hold on {_backups(kept)}, and nobody knows when that ends."
    return InBackups(says=says, count=len(old), until=None if kept else until)


def _backups(heads: list[Head]) -> str:
    return "1 backup" if len(heads) == 1 else f"{len(heads)} backups"


def _of_computer() -> InBackups:
    copies = workspace.list_backups(host.workspace())
    if not copies:
        return InBackups(says="The app has no copy of this workspace.", count=0, until=None)
    return InBackups(
        says=f"The app keeps up to {workspace.KEEP_BACKUPS} copies of its database in the folder of the "
        f"workspace, one for each day on which it runs, and the one from before the last update. There are "
        f"{len(copies)} now, and they can hold the rows, but not the files. Each new one takes the place "
        "of the oldest. The app does not know about other copies of this computer.",
        count=len(copies),
        until=None,
    )

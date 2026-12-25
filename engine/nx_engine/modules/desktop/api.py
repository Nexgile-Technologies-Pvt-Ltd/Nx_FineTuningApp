"""Routes of `desktop`. The app adds `/api/v1/desktop` in front of each path."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse
from pydantic import StringConstraints

from nx_engine.contracts.desktop import Desktop
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.desktop.service import can_back_up

router = APIRouter()


@router.get(
    "/updates/file",
    response_class=StreamingResponse,
    openapi_extra={
        "x-right": "desktop_only",
        "x-internal": "The app checks what comes and installs it.",
    },
)
def get_update_file(
    address: Annotated[str, Query(max_length=2000)],
    name: Annotated[str, Query(max_length=300)],
    start: Annotated[int, Query(ge=0)] = 0,
) -> StreamingResponse:
    """Pass on one file from the update address. 206 says that it begins at `start`."""
    file = registry.get(Desktop).open_update_file(address, name, start)
    return StreamingResponse(
        file.chunks,
        status_code=206 if file.start else 200,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


class BackupReady(ContractModel):
    ready: bool


@router.get("/backup-ready", openapi_extra={"x-right": "desktop_only"})
def get_backup_ready() -> BackupReady:
    """Say whether this version can make a backup. The app shows no backups without it."""
    return BackupReady(ready=can_back_up())


class BackupCopyInfo(ContractModel):
    """For the main process of the app alone, which never passes it on to a window."""

    folder: str
    name: str
    created_at: UtcDatetime
    database: str
    made_at: UtcDatetime
    recovery_key: str
    """Opens the copy on another computer. It goes into the encrypted file and nowhere else."""
    key_file: str
    own_key_file: str


@router.post(
    "/backup-copy",
    openapi_extra={"x-right": "desktop_only", "x-audit": ["desktop.backup_started"]},
)
def copy_for_backup() -> BackupCopyInfo:
    """Copy the database of the open workspace, also while jobs work. The app removes the copy."""
    copy = registry.get(Desktop).copy_for_backup()
    return BackupCopyInfo(
        folder=str(copy.folder),
        name=copy.name,
        created_at=copy.created_at,
        database=str(copy.database),
        made_at=copy.made_at,
        recovery_key=copy.recovery_key.reveal(),
        key_file=copy.key_file,
        own_key_file=copy.own_key_file,
    )


class RestoredFrom(ContractModel):
    made_at: UtcDatetime
    app: Annotated[str, StringConstraints(pattern=r"^[\w.+-]{1,40}$")]


@router.post(
    "/backup-restored",
    status_code=204,
    openapi_extra={"x-right": "desktop_only", "x-audit": ["desktop.backup_restored"]},
)
def note_restored(body: RestoredFrom) -> None:
    """The app has restored a backup as the workspace that is open now."""
    registry.get(Desktop).note_restored(body.made_at, body.app)

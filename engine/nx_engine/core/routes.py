"""Routes about the engine itself: is it alive, which modules run, and is any data made up."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import Field, StringConstraints

from .. import __version__
from . import artifacts, db, disks, host, registry
from . import workspace as files
from .errors import AppError, InvalidError
from .modules import ModuleInfo, all_modules
from .types import BigInt, ContractModel, Id, UtcDatetime
from .web import Problem, as_problem

router = APIRouter()


class Health(ContractModel):
    """The engine is running."""

    status: Literal["ok"]
    version: str


class ModuleStatus(ContractModel):
    """One module, and who answers for it."""

    name: str
    title: str
    source: Literal["real", "fake", "unavailable"]


class WorkspaceInfo(ContractModel):
    """A workspace on this computer."""

    folder: str
    id: Id | None = None
    name: str | None = None
    """Empty when the folder is gone or cannot be read. Ask the user where it is now."""
    created_at: UtcDatetime | None = None
    is_open: bool = False


class CoreStatus(ContractModel):
    """What the app frame needs to draw itself."""

    version: str
    modules: list[ModuleStatus]
    sample_data_from: list[str]
    """Modules whose stand-in gives made-up data. The app shows a banner when this is not empty."""
    workspace: WorkspaceInfo | None
    """The open workspace."""
    workspace_problem: Problem | None
    """Why no workspace is open. The app shows this instead of the screens."""


@router.get("/health")
def health() -> Health:
    """Say that the engine is running."""
    return Health(status="ok", version=__version__)


@router.get("/status")
def status(request: Request) -> CoreStatus:
    """List the modules, and which ones answer with made-up data."""
    active = registry.current()
    enabled: tuple[ModuleInfo, ...] = request.app.state.modules
    fakes = set(active.fakes_used)
    fakes.update(need for m in enabled for need in m.depends_on if active.source(need) == "fake")
    return CoreStatus(
        version=__version__,
        modules=[
            ModuleStatus(
                name=module.name,
                title=module.title,
                source=active.source(module.name),
            )
            for module in all_modules()
        ],
        sample_data_from=sorted(fakes),
        workspace=_opened(),
        workspace_problem=as_problem(problem) if (problem := host.current().problem) else None,
    )


# --- Workspaces --------------------------------------------------------------------------------------------

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


_NOT_LOGGED = "Changes no data in a workspace, only which one is open or on the list."


class NewWorkspace(ContractModel):
    """What a new workspace needs."""

    name: Name
    folder: str | None = Field(
        default=None, description="An empty or new folder. The app chooses one when this is empty."
    )


class Rename(ContractModel):
    """A new name."""

    name: Name


class FolderChoice(ContractModel):
    """A folder on this computer."""

    folder: str = Field(min_length=1)


class FolderCheck(ContractModel):
    """Whether a workspace can live in a folder."""

    folder: str
    problem: Problem | None
    """Empty when the folder is fine."""
    free_bytes: BigInt


class BackupInfo(ContractModel):
    """A copy of the database of a workspace."""

    made_at: UtcDatetime
    reason: str
    size_bytes: BigInt


class Storage(ContractModel):
    """How much space the open workspace takes."""

    database_bytes: BigInt
    log_bytes: BigInt
    """The write-ahead log. It grows while a long read is open."""
    longest_read_seconds: float
    free_bytes: BigInt
    warnings: list[str]


@router.get("/workspaces")
def list_workspaces() -> list[WorkspaceInfo]:
    """List the workspaces of this computer, the one that was used last first."""
    opened = host.current().workspace
    return [
        _info(known.workspace, opened)
        if known.workspace
        else WorkspaceInfo(folder=str(known.folder))
        for known in host.current().known()
    ]


@router.post("/workspaces", status_code=201, openapi_extra={"x-audit": ["core.workspace_created"]})
def create_workspace(body: NewWorkspace) -> WorkspaceInfo:
    """Make a new workspace and open it."""
    created = host.current().create(body.name, _folder(body.folder) if body.folder else None)
    return _info(created, created)


@router.post(
    "/workspaces/check-folder", openapi_extra={"x-audit": "Changes nothing: it looks at a folder."}
)
def check_folder(body: FolderChoice) -> FolderCheck:
    """Say whether a workspace can live in a folder, before anything is written there."""
    folder = _folder(body.folder)
    problem = None
    try:
        disks.check_folder(folder)
        disks.need_space(folder, disks.NEEDED_FREE)
        disks.check_writable(folder)
    except AppError as error:
        problem = as_problem(error)
    return FolderCheck(folder=str(folder), problem=problem, free_bytes=disks.free_bytes(folder))


@router.post("/workspaces/open-folder", openapi_extra={"x-audit": _NOT_LOGGED})
def open_folder(body: FolderChoice) -> WorkspaceInfo:
    """Open the workspace in a folder, for example one that the user moved by hand."""
    opened = host.current().open(_folder(body.folder))
    return _info(opened, opened)


@router.post("/workspaces/forget-folder", status_code=204, openapi_extra={"x-audit": _NOT_LOGGED})
def forget_folder(body: FolderChoice) -> None:
    """Take a workspace off the list. Its files stay."""
    host.current().forget(_folder(body.folder))


@router.post("/workspaces/{workspace_id}/open", openapi_extra={"x-audit": _NOT_LOGGED})
def open_workspace(workspace_id: Id) -> WorkspaceInfo:
    """Close the open workspace, and open this one."""
    engine = host.current()
    opened = engine.open(engine.find(workspace_id).folder)
    return _info(opened, opened)


@router.patch("/workspaces/{workspace_id}", openapi_extra={"x-audit": ["core.workspace_renamed"]})
def rename_workspace(workspace_id: Id, body: Rename) -> WorkspaceInfo:
    """Give a workspace another name."""
    return _info(host.current().rename(workspace_id, body.name), host.current().workspace)


@router.post("/workspaces/{workspace_id}/move", openapi_extra={"x-audit": ["core.workspace_moved"]})
def move_workspace(workspace_id: Id, body: FolderChoice) -> WorkspaceInfo:
    """Move a workspace to another folder on this computer."""
    moved = host.current().move(workspace_id, _folder(body.folder))
    return _info(moved, host.current().workspace)


@router.get("/workspaces/{workspace_id}/backups")
def list_backups(workspace_id: Id) -> list[BackupInfo]:
    """List the copies that the app made of a workspace, newest first."""
    return [
        BackupInfo(made_at=backup.made_at, reason=backup.reason, size_bytes=backup.size)
        for backup in files.list_backups(host.current().find(workspace_id))
    ]


@router.post(
    "/workspaces/{workspace_id}/restore", openapi_extra={"x-audit": ["core.workspace_restored"]}
)
def restore_workspace(workspace_id: Id) -> BackupInfo:
    """Go back to the latest good copy. The database as it is now is kept in the folder `damaged`."""
    backup = host.current().restore(workspace_id)
    return BackupInfo(made_at=backup.made_at, reason=backup.reason, size_bytes=backup.size)


class FileUser(ContractModel):
    """An object that uses a file."""

    object_type: str
    object_id: str
    label: str


class FileProblem(ContractModel):
    """A stored file that is gone or was changed outside the app."""

    digest: str
    kind: str
    state: artifacts.FileState
    used_by: list[FileUser]


class FileSpace(ContractModel):
    """How much the files of one kind take."""

    kind: str
    files: int
    size_bytes: BigInt
    unused_bytes: BigInt
    """The part that goes away by itself, because nothing uses it any more."""


@router.get("/files/problems")
def list_file_problems() -> list[FileProblem]:
    """List files that are missing or changed, with everything that needs them."""
    return [
        FileProblem(
            digest=file.digest,
            kind=file.kind,
            state=file.state,
            used_by=[
                FileUser(object_type=use.object_type, object_id=use.object_id, label=use.label)
                for use in file.uses
            ],
        )
        for file in artifacts.problems()
    ]


@router.get("/files/space")
def list_file_space() -> list[FileSpace]:
    """Say how much space each kind of file takes, the largest first."""
    return [
        FileSpace(
            kind=space.kind,
            files=space.files,
            size_bytes=space.size,
            unused_bytes=space.unused_size,
        )
        for space in artifacts.space()
    ]


@router.get("/storage")
def storage() -> Storage:
    """Say how much space the open workspace takes, and warn before it becomes a problem."""
    database, opened = db.current(), host.workspace()
    free = disks.free_bytes(opened.folder)
    warnings = []
    if free < disks.NEEDED_FREE:
        warnings.append(
            f"Only {disks.size_text(free)} are free. Free at least {disks.size_text(disks.NEEDED_FREE - free)}."
        )
    if database.wal_bytes() >= db.WAL_WARNING:
        warnings.append(
            f"The write-ahead log has grown to {disks.size_text(database.wal_bytes())}, because something has been "
            f"reading for {database.longest_read():.0f} seconds. Restart the app if this does not end."
        )
    return Storage(
        database_bytes=opened.database.stat().st_size,
        log_bytes=database.wal_bytes(),
        longest_read_seconds=database.longest_read(),
        free_bytes=free,
        warnings=warnings,
    )


def _folder(text: str) -> Path:
    folder = Path(text)
    if not folder.is_absolute():
        raise InvalidError(
            "The folder has to be a full path, such as C:\\Data or /home/ada/data.",
            next_step="Choose the folder again.",
            code="core.folder_not_absolute",
        )
    return folder


def _opened() -> WorkspaceInfo | None:
    opened = host.current().workspace
    return _info(opened, opened) if opened else None


def _info(workspace: files.Workspace, opened: files.Workspace | None) -> WorkspaceInfo:
    return WorkspaceInfo(
        folder=str(workspace.folder),
        id=workspace.id,
        name=workspace.name,
        created_at=workspace.created_at,
        is_open=opened is not None and opened.id == workspace.id,
    )

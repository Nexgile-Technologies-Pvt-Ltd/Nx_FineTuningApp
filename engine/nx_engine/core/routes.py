"""Routes about the engine itself: is it alive, which modules run, and is any data made up."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, StringConstraints

from .. import __version__
from . import artifacts, backup_watch, db, disks, events, host, jobs, registry
from . import workspace as files
from .backup import BACKUP, TEST
from .backup_place import BackupsOffError, Place
from .errors import AppError, DesktopOnlyError, InvalidError
from .event_stream import stream
from .modules import ModuleInfo, all_modules
from .restore import Report
from .types import BigInt, ContractModel, Id, Page, UtcDatetime
from .web import PageQuery, Problem, as_problem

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


def _on_desktop() -> None:
    """A team server has one workspace, and its admin decides where it is."""
    if host.current().is_server:
        raise DesktopOnlyError("Choosing a workspace or a folder")


DESKTOP_ONLY = [Depends(_on_desktop)]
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


@router.post(
    "/workspaces",
    status_code=201,
    dependencies=DESKTOP_ONLY,
    openapi_extra={"x-audit": ["core.workspace_created"]},
)
def create_workspace(body: NewWorkspace) -> WorkspaceInfo:
    """Make a new workspace and open it."""
    created = host.current().create(body.name, _folder(body.folder) if body.folder else None)
    return _info(created, created)


@router.post(
    "/workspaces/check-folder",
    dependencies=DESKTOP_ONLY,
    openapi_extra={"x-audit": "Changes nothing: it looks at a folder."},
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


@router.post(
    "/workspaces/open-folder", dependencies=DESKTOP_ONLY, openapi_extra={"x-audit": _NOT_LOGGED}
)
def open_folder(body: FolderChoice) -> WorkspaceInfo:
    """Open the workspace in a folder, for example one that the user moved by hand."""
    opened = host.current().open(_folder(body.folder))
    return _info(opened, opened)


@router.post(
    "/workspaces/close",
    status_code=204,
    dependencies=DESKTOP_ONLY,
    openapi_extra={"x-right": "desktop_only", "x-audit": _NOT_LOGGED},
)
def close_workspace() -> None:
    """Close the open workspace without opening another one."""
    host.current().leave()


@router.post(
    "/workspaces/forget-folder",
    status_code=204,
    dependencies=DESKTOP_ONLY,
    openapi_extra={"x-audit": _NOT_LOGGED},
)
def forget_folder(body: FolderChoice) -> None:
    """Take a workspace off the list. Its files stay."""
    host.current().forget(_folder(body.folder))


@router.post(
    "/workspaces/{workspace_id}/open",
    dependencies=DESKTOP_ONLY,
    openapi_extra={"x-audit": _NOT_LOGGED},
)
def open_workspace(workspace_id: Id) -> WorkspaceInfo:
    """Close the open workspace, and open this one."""
    engine = host.current()
    opened = engine.open(engine.find(workspace_id).folder)
    return _info(opened, opened)


@router.patch(
    "/workspaces/{workspace_id}",
    dependencies=DESKTOP_ONLY,
    openapi_extra={"x-audit": ["core.workspace_renamed"]},
)
def rename_workspace(workspace_id: Id, body: Rename) -> WorkspaceInfo:
    """Give a workspace another name."""
    return _info(host.current().rename(workspace_id, body.name), host.current().workspace)


@router.post(
    "/workspaces/{workspace_id}/move",
    dependencies=DESKTOP_ONLY,
    openapi_extra={"x-audit": ["core.workspace_moved"]},
)
def move_workspace(workspace_id: Id, body: FolderChoice) -> WorkspaceInfo:
    """Move a workspace to another folder on this computer."""
    moved = host.current().move(workspace_id, _folder(body.folder))
    return _info(moved, host.current().workspace)


@router.get("/workspaces/{workspace_id}/backups", dependencies=DESKTOP_ONLY)
def list_backups(workspace_id: Id) -> list[BackupInfo]:
    """List the copies that the app made of a workspace, newest first."""
    return [
        BackupInfo(made_at=backup.made_at, reason=backup.reason, size_bytes=backup.size)
        for backup in files.list_backups(host.current().find(workspace_id))
    ]


@router.post(
    "/workspaces/{workspace_id}/restore",
    dependencies=DESKTOP_ONLY,
    openapi_extra={"x-audit": ["core.workspace_restored"]},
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
    if waiting := jobs.runner().not_saved():
        warnings.append(
            f"The end of {', '.join(waiting)} is not saved yet. The app keeps trying, so leave it open and free "
            "some space."
        )
    return Storage(
        database_bytes=opened.database.stat().st_size,
        log_bytes=database.wal_bytes(),
        longest_read_seconds=database.longest_read(),
        free_bytes=free,
        warnings=warnings,
    )


# --- Jobs and live events ------------------------------------------------------------------------------------


class JobInfo(ContractModel):
    """A piece of slow work, such as an import or a training run."""

    id: Id
    kind: str
    title: str
    """In plain words, for example "Train Claims triage"."""
    state: jobs.JobState
    project_id: Id | None
    screen_path: str | None
    """The screen that shows it."""
    done: BigInt | None
    total: BigInt | None
    note: str | None
    """What it is doing now."""
    seconds_left: float | None
    """Empty as long as there is too little history to say."""
    seconds: float
    """How long it has worked, without the time it waited or the computer slept."""
    code: str | None
    reason: str | None
    """Why it failed."""
    next_step: str | None
    can_pause: bool
    can_start_again: bool
    stopping: jobs.Stop | None
    """What the user asked for, and what has not happened yet."""
    is_saved: bool
    """False when the last change is not on the disk yet, for example because the disk is full."""
    created_at: UtcDatetime
    started_at: UtcDatetime | None
    finished_at: UtcDatetime | None
    changed_at: UtcDatetime


def _job(job: jobs.Job) -> JobInfo:
    names = JobInfo.model_fields.keys() - {"can_start_again"}
    return JobInfo(
        **{name: getattr(job, name) for name in names},
        can_start_again=job.state in (jobs.JobState.FAILED, jobs.JobState.CANCELLED),
    )


@router.get("/jobs")
def list_jobs(
    page: PageQuery,
    state: Annotated[
        Literal["active", "ended"] | jobs.JobState | None,
        Query(description="`active` is queued, running or paused. `ended` is all others."),
    ] = None,
    project_id: Id | None = None,
    kind: str | None = None,
) -> Page[JobInfo]:
    """List jobs, the newest first."""
    match state:
        case None:
            states: tuple[jobs.JobState, ...] = ()
        case "active":
            states = jobs.ACTIVE
        case "ended":
            states = jobs.FINAL
        case one:
            states = (jobs.JobState(one),)
    found = jobs.find(page, states=states, project_id=project_id, kind=kind)
    return Page[JobInfo](items=[_job(job) for job in found.items], next_cursor=found.next_cursor)


@router.get("/jobs/{job_id}")
def get_job(job_id: Id) -> JobInfo:
    """Return one job."""
    return _job(jobs.get(job_id))


@router.post("/jobs/{job_id}/pause", openapi_extra={"x-audit": ["core.job_paused"]})
def pause_job(job_id: Id) -> JobInfo:
    """Stop a job so that it can go on later. A running job stops at the next point it can go on from."""
    job = jobs.pause(job_id)
    host.note("core.job_paused", "job", job_id)
    return _job(job)


@router.post("/jobs/{job_id}/resume", openapi_extra={"x-audit": ["core.job_resumed"]})
def resume_job(job_id: Id) -> JobInfo:
    """Let a paused job go on."""
    job = jobs.resume(job_id)
    host.note("core.job_resumed", "job", job_id)
    return _job(job)


@router.post("/jobs/{job_id}/cancel", openapi_extra={"x-audit": ["core.job_cancelled"]})
def cancel_job(job_id: Id) -> JobInfo:
    """Stop a job for good, within 10 seconds. A job that has ended already stays as it is."""
    job = jobs.cancel(job_id)
    host.note("core.job_cancelled", "job", job_id)
    return _job(job)


@router.post("/jobs/{job_id}/start-again", openapi_extra={"x-audit": ["core.job_started_again"]})
def start_job_again(job_id: Id) -> JobInfo:
    """Put a failed or cancelled job back in the queue."""
    job = jobs.start_again(job_id)
    host.note("core.job_started_again", "job", job_id)
    return _job(job)


@router.get(
    "/events",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Events as they happen. Each has an `id`, a topic as `event`, and JSON as `data`.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
    },
)
async def listen_to_events(
    topics: Annotated[
        str | None,
        Query(description="Separated by commas. `jobs` also stands for `jobs.progress`."),
    ] = None,
    last_event_id: Annotated[
        str | None, Header(description="The last event that arrived. The stream goes on after it.")
    ] = None,
) -> StreamingResponse:
    """Send events as they happen, as [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html).

    `events.missed` means that some are gone for good, because the caller was away for too long. Load everything
    again then.
    """
    wanted = [topic.strip() for topic in (topics or "").split(",") if topic.strip()]
    last = int(last_event_id) if last_event_id and last_event_id.isdecimal() else None
    return StreamingResponse(
        stream(events.hub(), wanted, last),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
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


# --- The team server: backups ---------------------------------------------------------------------------------

_BACKUPS = "/server/backups"
_SEE = {"x-right": "look everywhere"}


def _manages(audit: str) -> dict[str, object]:
    return {"x-right": "manage everywhere", "x-audit": [audit]}


def _on_server() -> None:
    if not host.current().is_server:
        raise BackupsOffError


ON_SERVER = [Depends(_on_server)]


class ServerBackups(ContractModel):
    """How the backups of a team server are."""

    is_on: bool
    on_hold_since: UtcDatetime | None
    """The server was restored, and starts no work until an admin lets it."""
    problems: list[Problem]
    """Everything that somebody has to look at. Empty when all is well."""
    last_backup: JobInfo | None
    """The newest complete one."""
    last_backup_of: UtcDatetime | None
    """Everything up to this moment is safe."""
    last_test: JobInfo | None
    """The newest one that could be restored as a test."""
    last_test_seconds: float | None
    """How long that restore took."""
    working: list[Id]
    """The jobs that make or test a backup now."""
    restored_from: Id | None
    """The backup that this server came from."""
    lost_seconds: float | None
    """How old that backup was when the old server stopped."""
    restore_report: str | None
    """What came back, how long it took and how much was lost, as text."""


class StoredBackup(ContractModel):
    """One backup in its place."""

    id: Id
    snapshot_at: UtcDatetime
    expires_at: UtcDatetime
    is_complete: bool
    can_open: bool
    """False when this server does not have the key that sealed it."""
    key_id: str
    rows: BigInt
    files: BigInt
    size_bytes: BigInt
    app_version: str
    hold_reason: str | None
    """Why it stays although it has expired."""


class HoldRequest(ContractModel):
    """Why a backup has to stay."""

    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


@router.get(_BACKUPS, dependencies=ON_SERVER, openapi_extra=_SEE)
def backup_status() -> ServerBackups:
    """Say how the backups are, and what is wrong with them."""
    found = backup_watch.status()
    restore = found.restore or {}
    return ServerBackups(
        is_on=found.is_on,
        on_hold_since=found.on_hold_since,
        problems=[as_problem(problem) for problem in found.problems],
        last_backup=_job(found.last_backup) if found.last_backup else None,
        last_backup_of=found.last_backup.result["snapshot_at"] if found.last_backup else None,
        last_test=_job(found.last_test) if found.last_test else None,
        last_test_seconds=found.last_test.result["seconds"] if found.last_test else None,
        working=list(found.working),
        restored_from=restore.get("backup_id"),
        lost_seconds=restore.get("lost_seconds"),
        restore_report=Report(**restore).text() if restore else None,
    )


@router.get(f"{_BACKUPS}/stored", dependencies=ON_SERVER, openapi_extra=_SEE)
def list_stored_backups() -> list[StoredBackup]:
    """List the backups that are in their place, the newest first. This asks the storage."""

    def look(place: Place) -> list[StoredBackup]:
        holds = place.holds()
        return [
            StoredBackup(
                id=head.id,
                snapshot_at=head.snapshot_at,
                expires_at=head.expires_at,
                is_complete=head.is_complete,
                can_open=head.key_id in place.keys,
                key_id=head.key_id,
                rows=head.rows,
                files=head.files,
                size_bytes=head.size,
                app_version=head.app_version,
                hold_reason=holds[head.id].reason if head.id in holds else None,
            )
            for head in place.heads()
        ]

    return backup_watch.with_place(look)


@router.post(
    _BACKUPS,
    status_code=202,
    dependencies=ON_SERVER,
    openapi_extra=_manages("core.backup_started"),
)
def back_up_now() -> JobInfo:
    """Make a backup now. Returns the one that runs already, if there is one."""
    job_id = backup_watch.start_now(BACKUP)
    host.note("core.backup_started", "job", job_id)
    return _job(jobs.get(job_id))


@router.post(
    f"{_BACKUPS}/test",
    status_code=202,
    dependencies=ON_SERVER,
    openapi_extra=_manages("core.backup_test_started"),
)
def test_backup_now() -> JobInfo:
    """Restore the newest backup beside the real data, compare everything, and take it back."""
    job_id = backup_watch.start_now(TEST)
    host.note("core.backup_test_started", "job", job_id)
    return _job(jobs.get(job_id))


@router.put(
    f"{_BACKUPS}/{{backup_id}}/hold",
    status_code=204,
    dependencies=ON_SERVER,
    openapi_extra=_manages("core.backup_held"),
)
def hold_backup(backup_id: Id, body: HoldRequest) -> None:
    """Keep a backup whatever its age, for example because of a lawsuit."""
    backup_watch.hold(backup_id, body.reason)
    host.note("core.backup_held", "backup", backup_id)


@router.delete(
    f"{_BACKUPS}/{{backup_id}}/hold",
    status_code=204,
    dependencies=ON_SERVER,
    openapi_extra=_manages("core.backup_let_go"),
)
def let_backup_go(backup_id: Id) -> None:
    """Let a backup expire like the others."""
    backup_watch.let_go(backup_id)
    host.note("core.backup_let_go", "backup", backup_id)


@router.post(
    "/server/start-work",
    status_code=204,
    dependencies=ON_SERVER,
    openapi_extra=_manages("core.hold_ended"),
)
def start_work() -> None:
    """Let a restored server run its jobs, schedules and backups. Call it when the old server is off."""
    host.current().end_hold()

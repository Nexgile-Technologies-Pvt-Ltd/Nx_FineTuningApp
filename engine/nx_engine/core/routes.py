"""Routes about the engine itself: is it alive, which modules run, and is any data made up."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, StringConstraints

from .. import __version__
from . import artifacts, db, disks, events, host, jobs, registry, slow_queries
from . import workspace as files
from .errors import AppError, DesktopOnlyError, InvalidError
from .event_stream import stream
from .modules import ModuleInfo, all_modules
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
        database_bytes=database.size_bytes(),
        log_bytes=database.wal_bytes(),
        longest_read_seconds=database.longest_read(),
        free_bytes=free,
        warnings=warnings,
    )


class ReadAsAWhole(ContractModel):
    """A large table that a question read from the first row to the last. An index may be missing."""

    name: str
    rows: BigInt
    """As the database estimates it."""


class SlowQueryInfo(ContractModel):
    """A question to the database that took too long, without the values in it."""

    statement: str
    times: BigInt
    total_seconds: float
    longest_seconds: float
    last_at: UtcDatetime
    whole_tables: list[ReadAsAWhole]


class MissingIndexInfo(ContractModel):
    """An index that this version of the app needs and the database does not have."""

    table: str
    name: str
    columns: list[str]


class SlowQueryReport(ContractModel):
    """What makes the database slow."""

    since: UtcDatetime
    """The workspace was opened then. Nothing is known from before."""
    slow_seconds: float
    """A question that takes longer is in the list."""
    slow: list[SlowQueryInfo]
    """The ones that took the most time together come first."""
    missing_indexes: list[MissingIndexInfo]


@router.get("/storage/slow-queries", openapi_extra={"x-right": "look everywhere"})
def get_slow_queries() -> SlowQueryReport:
    """List the questions to the database that take too long, and the indexes that are missing."""
    database, engine = db.current(), host.current()
    return SlowQueryReport(
        since=database.slow.since,
        slow_seconds=slow_queries.SLOW_SECONDS,
        slow=[
            SlowQueryInfo(
                statement=it.statement,
                times=it.times,
                total_seconds=it.total_seconds,
                longest_seconds=it.longest_seconds,
                last_at=it.last_at,
                whole_tables=[ReadAsAWhole(name=t.name, rows=t.rows) for t in it.whole_tables],
            )
            for it in database.slow.list()
        ],
        missing_indexes=[
            MissingIndexInfo(table=it.table, name=it.name, columns=list(it.columns))
            for it in database.missing_indexes(engine.modules)
        ],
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


def job_info(job: jobs.Job) -> JobInfo:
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
    return Page[JobInfo](
        items=[job_info(job) for job in found.items], next_cursor=found.next_cursor
    )


@router.get("/jobs/{job_id}")
def get_job(job_id: Id) -> JobInfo:
    """Return one job."""
    return job_info(jobs.get(job_id))


@router.post("/jobs/{job_id}/pause", openapi_extra={"x-audit": ["core.job_paused"]})
def pause_job(job_id: Id) -> JobInfo:
    """Stop a job so that it can go on later. A running job stops at the next point it can go on from."""
    job = jobs.pause(job_id)
    host.note("core.job_paused", "job", job_id)
    return job_info(job)


@router.post("/jobs/{job_id}/resume", openapi_extra={"x-audit": ["core.job_resumed"]})
def resume_job(job_id: Id) -> JobInfo:
    """Let a paused job go on."""
    job = jobs.resume(job_id)
    host.note("core.job_resumed", "job", job_id)
    return job_info(job)


@router.post("/jobs/{job_id}/cancel", openapi_extra={"x-audit": ["core.job_cancelled"]})
def cancel_job(job_id: Id) -> JobInfo:
    """Stop a job for good, within 10 seconds. A job that has ended already stays as it is."""
    job = jobs.cancel(job_id)
    host.note("core.job_cancelled", "job", job_id)
    return job_info(job)


@router.post("/jobs/{job_id}/start-again", openapi_extra={"x-audit": ["core.job_started_again"]})
def start_job_again(job_id: Id) -> JobInfo:
    """Put a failed or cancelled job back in the queue."""
    job = jobs.start_again(job_id)
    host.note("core.job_started_again", "job", job_id)
    return job_info(job)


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

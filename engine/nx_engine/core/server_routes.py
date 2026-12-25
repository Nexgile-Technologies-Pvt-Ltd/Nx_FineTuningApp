"""Routes that only a team server has: its backups, its licence, and what its bundle brought."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import StringConstraints

from . import availability, backup_watch, host, jobs, licence
from .backup import BACKUP, TEST
from .backup_place import Place
from .errors import ConflictError
from .restore import Report
from .routes import JobInfo, job_info
from .types import BigInt, ContractModel, Id, UtcDatetime, utc_now
from .web import Problem, as_problem

router = APIRouter()

_BACKUPS = "/server/backups"
_SEE = {"x-right": "look everywhere"}


def _manages(audit: str) -> dict[str, object]:
    return {"x-right": "manage everywhere", "x-audit": [audit]}


def _on_server() -> None:
    if not host.current().is_server:
        raise ConflictError(
            "Only a team server has this.",
            next_step="Connect the app to a team server.",
            code="core.server_only",
        )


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
        last_backup=job_info(found.last_backup) if found.last_backup else None,
        last_backup_of=found.last_backup.result["snapshot_at"] if found.last_backup else None,
        last_test=job_info(found.last_test) if found.last_test else None,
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
    return job_info(jobs.get(job_id))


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
    return job_info(jobs.get(job_id))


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


# --- The licence and the bundle (E02.4) ----------------------------------------------------------------------------------


class ServerLicence(ContractModel):
    """What the licence file of this server allows."""

    state: licence.State
    customer: str | None
    issued_on: date | None
    ends_on: date | None
    """The last day on which new training may start, in UTC."""
    days_left: int | None
    today: date
    """What this server takes for today. When it is wrong, its clock is."""
    problems: list[Problem]


@router.get("/server/licence", dependencies=ON_SERVER, openapi_extra=_SEE)
def get_licence() -> ServerLicence:
    """Say until when new training may start. Models go on answering after that."""
    found = licence.standing()
    said = found.licence
    return ServerLicence(
        state=found.state,
        customer=said.customer if said else None,
        issued_on=said.issued_on if said else None,
        ends_on=said.ends_on if said else None,
        days_left=found.days_left,
        today=found.today,
        problems=[as_problem(problem) for problem in found.problems],
    )


# --- Availability (E02.5) ------------------------------------------------------------------------------------------------


class AvailabilityOf(ContractModel):
    """How often one model, or all of them together, gave an answer."""

    target_id: str | None
    """Empty for the router, which is all models together."""
    answered: BigInt
    failed: BigInt
    availability: float | None
    """From 0 to 1. Empty when there was no request that counts."""
    reaches_target: bool | None


class ServerAvailability(ContractModel):
    """The availability in one month, from the requests of agents."""

    since: UtcDatetime
    until: UtcDatetime
    formula: str
    target: float
    """What NFR-5 asks for."""
    router: AvailabilityOf
    models: list[AvailabilityOf]
    left_out: BigInt
    """Requests that were refused by a rule, a limit or a key, that the model did not accept, or whose caller hung up."""


@router.get("/server/availability", dependencies=ON_SERVER, openapi_extra=_SEE)
def get_availability(
    month: Annotated[str, Query(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")] = "",
) -> ServerAvailability:
    """Say how often agents got an answer in a month such as `2026-12`, in UTC. Without a month: in this one."""
    today = utc_now()
    year, number = map(int, month.split("-")) if month else (today.year, today.month)
    found = availability.report(*availability.month(year, number))

    def shown(one: availability.Availability) -> AvailabilityOf:
        return AvailabilityOf(
            target_id=one.target_id,
            answered=one.answered,
            failed=one.failed,
            availability=one.share,
            reaches_target=None if one.share is None else one.share >= availability.TARGET,
        )

    return ServerAvailability(
        since=found.since,
        until=found.until,
        formula=availability.FORMULA,
        target=availability.TARGET,
        router=shown(found.router),
        models=[shown(one) for one in found.models],
        left_out=found.left_out,
    )


class BundledModel(ContractModel):
    """A base model that came with the bundle."""

    id: str
    """Its ID in the catalogue."""
    role: str
    folder: str
    """Load it from here: `POST /api/v1/catalogue/models/{id}/files/load`."""


class BundledPack(ContractModel):
    """An add-on pack that came with the bundle."""

    kind: str
    file: str
    """Install it from here: `POST /api/v1/compute/packs/{kind}/install-from-file`."""


class ServerBundle(ContractModel):
    """What the bundle for a network without internet brought."""

    models: list[BundledModel]
    packs: list[BundledPack]


@router.get(
    "/server/bundle", dependencies=ON_SERVER, openapi_extra={"x-right": "manage everywhere"}
)
def get_bundle() -> ServerBundle:
    """List the models and packs that wait on the volume of the server, so that they can be added."""
    found = host.current().bundle
    return ServerBundle(
        models=[BundledModel(id=it.id, role=it.role, folder=str(it.folder)) for it in found.models],
        packs=[BundledPack(kind=it.kind, file=str(it.file)) for it in found.packs],
    )

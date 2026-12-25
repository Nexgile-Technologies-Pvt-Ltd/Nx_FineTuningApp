"""Routes for the files of models: loading, checking, private addresses and imports (E12.2)."""

from __future__ import annotations

from pathlib import Path
from typing import Self

from fastapi import APIRouter
from pydantic import Field, model_validator

from nx_engine.contracts.catalogue import CatalogueError, LicenceClass, ModelGap, ModelUse
from nx_engine.core.jobs import JobState
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.catalogue.answers import (
    DecisionOut,
    LicenceOut,
    decision_out,
    licence_out,
    the_service,
)
from nx_engine.modules.catalogue.weights.addresses import ORGANISATION_ID, Address
from nx_engine.modules.catalogue.weights.loads import Load, LoadKind, Problem
from nx_engine.modules.catalogue.weights.service import Candidate, FilesState

router = APIRouter()

LOADED = {"x-audit": ["catalogue.model_downloaded", "catalogue.model_copied"]}


class RequestError(CatalogueError):
    code = "catalogue.request_not_valid"
    status = 422
    next_step = "Correct the form, then try again."


# --- what the screens get --------------------------------------------------


class ProblemOut(ContractModel):
    code: str
    detail: str
    next_step: str


class LoadOut(ContractModel):
    """A download, a copy from a folder or a check. Its ID is also the ID of its job."""

    id: str
    model_id: str
    name: str
    kind: LoadKind
    state: JobState
    is_stopping: bool = Field(description="It was asked to pause or to end, and still works.")
    is_import: bool = Field(description="The model joins the catalogue when this has ended.")
    came_from: str
    done_bytes: int
    total_bytes: int
    bytes_per_second: float | None
    is_cut_off: bool = Field(
        description="The connection is away, and the app tries again by itself."
    )
    seconds_left: float | None
    problem: ProblemOut | None
    started_at: UtcDatetime
    ended_at: UtcDatetime | None


class AddressOut(ContractModel):
    id: str
    name: str
    url: str
    hosts: list[str] = Field(description="What the user allows, with the port when it is not 443.")
    is_allowed: bool
    has_token: bool
    can_be_removed: bool
    set_by_organisation: bool = Field(
        description="Then it is the only one, and nobody can add any."
    )


class FilesOut(ContractModel):
    """The files of one model on this computer."""

    state: FilesState
    is_checking: bool
    size_bytes: int | None
    missing_bytes: int | None
    needed_bytes: int | None = Field(description="Free space that the disk needs for the rest.")
    free_bytes: int
    seconds: float | None = Field(description="How long the rest takes at the usual speed.")
    address: AddressOut | None = Field(description="Null when it can only come from a folder.")
    came_from: str | None
    kept_at: UtcDatetime | None
    checked_at: UtcDatetime | None
    weights_digest: str | None
    file_count: int | None
    unproven: list[str] = Field(description="Files for which the source named no digest.")
    added: list[str] = Field(description="Files that the user added.")
    gaps: list[ModelGap] = Field(description="What is missing before the model can be trained.")
    folder: Path | None
    load: LoadOut | None
    problem: ProblemOut | None


class LoadIn(ContractModel):
    """Load from the internet, from a private address or from a folder."""

    allow: bool = Field(
        default=False, description="The user agreed that the app connects to the address."
    )
    address_id: str | None = Field(
        default=None, max_length=100, description="A private server that has the same model."
    )
    folder: Path | None = None


class Removed(ContractModel):
    files_are_gone: bool = Field(description="False when another workspace still uses them.")


class PathIn(ContractModel):
    path: Path = Field(description="A folder or a file on this computer.")


class Gaps(ContractModel):
    gaps: list[ModelGap]


class NewestVersion(ContractModel):
    revision: str = Field(description="The commit that the source shows now.")
    is_newer: bool
    fixed_revision: str = Field(description="The one that stays in use.")
    url: str


class AddressIn(ContractModel):
    name: str = Field(max_length=80)
    url: str = Field(max_length=500)
    is_internal: bool = Field(
        default=False, description="The server is inside the company's own network."
    )


class TokenIn(ContractModel):
    token: str | None = Field(max_length=500, description="Null forgets the token.")
    session_only: bool = False


class SourceIn(ContractModel):
    """A model that is not in the catalogue. Name either a repository or a folder."""

    repository: str | None = Field(default=None, max_length=300)
    revision: str | None = Field(default=None, max_length=200)
    address_id: str | None = Field(default=None, max_length=100)
    folder: Path | None = None
    name: str | None = Field(default=None, max_length=120)
    licence_name: str | None = Field(
        default=None, max_length=120, description="Only needed when the files name no licence."
    )

    @model_validator(mode="after")
    def _one_place(self) -> Self:
        if (self.folder is None) == (not (self.repository or "").strip()):
            raise ValueError("Enter a repository or a folder.")
        return self


class LookIn(SourceIn):
    allow: bool = False


class ImportIn(SourceIn):
    approved_by: str | None = Field(default=None, max_length=200)


class LeftOutOut(ContractModel):
    names: list[str]
    reason: str


class CandidateOut(ContractModel):
    """What an import would bring. Nothing large was loaded yet."""

    model_id: str
    name: str
    use: ModelUse
    publisher: str | None
    repository: str | None
    revision: str | None = Field(description="The commit that the import is fixed to.")
    newest_revision: str | None = Field(description="Set when the source shows a newer one.")
    came_from: str
    size_bytes: int
    needed_bytes: int
    free_bytes: int
    file_count: int
    left_out: list[LeftOutOut]
    licence: LicenceOut | None
    licence_class: LicenceClass
    licence_note: str
    architecture: str | None
    context_length: int | None
    gaps: list[ModelGap]
    warnings: list[str]
    decision: DecisionOut
    needs_approval: bool = Field(description="Somebody has to say that the licence is fine.")


# --- the files of one model -------------------------------------------------


@router.get("/models/{model_id}/files")
def get_files(model_id: str) -> FilesOut:
    """Say whether the files of a model are on this computer, and how they can come here."""
    service = the_service()
    entry = service.get_model(model_id)
    status = service.files.status(entry)
    kept = status.kept
    return FilesOut(
        state=status.state,
        is_checking=status.is_checking,
        size_bytes=status.size,
        missing_bytes=status.missing,
        needed_bytes=status.needed,
        free_bytes=status.free,
        seconds=status.seconds,
        address=_address(status.address) if status.address else None,
        came_from=kept.came_from if kept else None,
        kept_at=kept.kept_at if kept else None,
        checked_at=kept.checked_at if kept else None,
        weights_digest=kept.weights_digest if kept else None,
        file_count=len(kept.files) if kept else None,
        unproven=list(kept.unproven) if kept else [],
        added=list(kept.added) if kept else [],
        gaps=list(kept.gaps) if kept else [],
        folder=status.folder,
        load=_load(status.load) if status.load else None,
        problem=_problem(status.problem),
    )


@router.post("/models/{model_id}/files/load", status_code=202, openapi_extra=LOADED)
def load_files(model_id: str, body: LoadIn) -> LoadOut:
    """Load the files of a model of the catalogue. A second call goes on with the first one."""
    service = the_service()
    entry = service.get_model(model_id)
    if body.folder is not None:
        return _load(service.files.copy(entry, body.folder))
    address = service.files.address_of(entry)
    if body.address_id:
        address = service.files.addresses.get(body.address_id)
    if body.allow and address:
        service.files.addresses.allow(address)
    return _load(service.files.download(entry, address_id=body.address_id))


@router.post(
    "/models/{model_id}/files/check",
    status_code=202,
    openapi_extra={"x-audit": ["catalogue.model_checked"]},
)
def check_files(model_id: str) -> LoadOut:
    """Read every byte of the files, and compare it with the digests."""
    service = the_service()
    return _load(service.files.start_check(service.get_model(model_id)))


@router.delete(
    "/models/{model_id}/files", openapi_extra={"x-audit": ["catalogue.model_files_removed"]}
)
def remove_files(model_id: str) -> Removed:
    """Delete the files from this computer. The model stays in the catalogue."""
    service = the_service()
    return Removed(files_are_gone=service.files.remove(service.get_model(model_id)))


@router.post(
    "/models/{model_id}/files/add", openapi_extra={"x-audit": ["catalogue.model_files_added"]}
)
def add_files(model_id: str, body: PathIn) -> Gaps:
    """Add a missing tokenizer or chat template, and return what is still missing."""
    service = the_service()
    return Gaps(gaps=list(service.files.add_missing(service.get_model(model_id), body.path)))


@router.post(
    "/models/{model_id}/files/newest",
    openapi_extra={"x-audit": "Changes nothing: it asks the source which version it shows."},
)
def get_newest(model_id: str) -> NewestVersion:
    """Ask the source for its newest version. The fixed one stays in use."""
    service = the_service()
    entry = service.get_model(model_id)
    address = service.files.address_of(entry)
    revision = service.files.newest(entry)
    return NewestVersion(
        revision=revision,
        is_newer=revision != entry.revision,
        fixed_revision=entry.revision or "",
        url=f"{address.url if address else ''}/{entry.repository}/commits/main",
    )


@router.delete(
    "/models/{model_id}",
    status_code=204,
    openapi_extra={"x-audit": ["catalogue.model_removed"]},
)
def remove_model(model_id: str) -> None:
    """Take an imported model out of the catalogue, with its files."""
    service = the_service()
    entry = service.get_model(model_id)
    service.files.forget(entry, service.lines_that_used(entry.id))


# --- downloads ---------------------------------------------------------------


@router.get("/loads")
def list_loads() -> list[LoadOut]:
    """Return every download, copy and check that runs, waits or can go on."""
    return [_load(load) for load in the_service().files.loads.open()]


@router.post(
    "/loads/{load_id}/pause",
    openapi_extra={"x-audit": "It is the same download, which was noted when it started."},
)
def pause_load(load_id: str) -> LoadOut:
    """Stop it, and keep what was loaded."""
    return _load(the_service().files.loads.pause(load_id))


@router.post("/loads/{load_id}/continue", openapi_extra=LOADED)
def continue_load(load_id: str) -> LoadOut:
    """Go on where it stopped."""
    return _load(the_service().files.loads.go_on(load_id))


@router.post("/loads/{load_id}/cancel", openapi_extra=LOADED)
def cancel_load(load_id: str) -> LoadOut:
    """End it, and delete what was loaded."""
    return _load(the_service().files.loads.cancel(load_id))


# --- addresses ----------------------------------------------------------------


@router.get("/addresses")
def list_addresses() -> list[AddressOut]:
    """Return Hugging Face and the private servers that work like it."""
    return [_address(address) for address in the_service().files.addresses.list()]


@router.post(
    "/addresses",
    status_code=201,
    openapi_extra={"x-audit": ["catalogue.address_added"]},
)
def add_address(body: AddressIn) -> AddressOut:
    """Add a private server, and allow the app to load models from it."""
    addresses = the_service().files.addresses
    address = addresses.add(body.name, body.url)
    addresses.allow(address, internal=body.is_internal)
    return _address(address)


@router.delete(
    "/addresses/{address_id}",
    status_code=204,
    openapi_extra={"x-audit": ["catalogue.address_removed"]},
)
def remove_address(address_id: str) -> None:
    """Remove a private server, its token and its permission. Its models stay."""
    the_service().files.addresses.remove(address_id)


@router.put(
    "/addresses/{address_id}/token",
    openapi_extra={"x-audit": "The module `security` notes each token that is kept or deleted."},
)
def set_token(address_id: str, body: TokenIn) -> AddressOut:
    """Keep a token in the secret store of the system, or forget it. No route returns it."""
    addresses = the_service().files.addresses
    addresses.set_token(address_id, body.token, session_only=body.session_only)
    return _address(addresses.get(address_id))


# --- importing another model ----------------------------------------------------


@router.post(
    "/import/look",
    openapi_extra={"x-audit": "Keeps nothing: it reads the small files of the model."},
)
def look_at_model(body: LookIn) -> CandidateOut:
    """Say what an import would bring: files, licence and size. Unsafe models end here."""
    files = the_service().files
    if body.allow and body.folder is None:
        files.addresses.allow(files.addresses.get(body.address_id))
    return _candidate(_look(body))


@router.post("/import", status_code=202, openapi_extra={"x-audit": ["catalogue.model_imported"]})
def import_model(body: ImportIn) -> LoadOut:
    """Load the model. It joins the catalogue when every file has passed its checks."""
    if body.folder is None and not body.revision:
        raise RequestError(
            "The import does not name a version.",
            next_step="Look at the model first. The answer names the version to import.",
        )
    return _load(the_service().files.start_import(_look(body), approved_by=body.approved_by))


def _look(body: SourceIn) -> Candidate:
    service = the_service()
    if body.folder is not None:
        return service.files.look_into(
            body.folder, known=service.find, name=body.name, licence_name=body.licence_name
        )
    return service.files.look_up(
        body.repository or "",
        known=service.find,
        revision=body.revision,
        address_id=body.address_id,
        licence_name=body.licence_name,
    )


# --- turning records into answers -------------------------------------------------


def _problem(problem: Problem | None) -> ProblemOut | None:
    if problem is None:
        return None
    return ProblemOut(code=problem.code, detail=problem.detail, next_step=problem.next_step)


def _load(load: Load) -> LoadOut:
    return LoadOut(
        id=load.id,
        model_id=load.model_id,
        name=load.name,
        kind=load.kind,
        state=load.state,
        is_stopping=load.is_stopping,
        is_import=load.is_import,
        came_from=load.came_from,
        done_bytes=load.done_bytes,
        total_bytes=load.total_bytes,
        bytes_per_second=load.bytes_per_second,
        is_cut_off=load.is_cut_off,
        seconds_left=load.seconds_left,
        problem=_problem(load.problem),
        started_at=load.started_at,
        ended_at=load.ended_at,
    )


def _address(address: Address) -> AddressOut:
    addresses = the_service().files.addresses
    return AddressOut(
        id=address.id,
        name=address.name,
        url=address.url,
        hosts=[host if port == 443 else f"{host}:{port}" for host, port in address.hosts],
        is_allowed=addresses.is_allowed(address),
        has_token=addresses.has_token(address),
        can_be_removed=address.created_at is not None,
        set_by_organisation=address.id == ORGANISATION_ID,
    )


def _candidate(candidate: Candidate) -> CandidateOut:
    record, look = candidate.record, candidate.look
    return CandidateOut(
        model_id=record.model_id,
        name=record.name,
        use=record.use,
        publisher=record.publisher,
        repository=record.repository,
        revision=record.revision or None,
        newest_revision=candidate.newest,
        came_from=candidate.came_from,
        size_bytes=look.size,
        needed_bytes=candidate.needed,
        free_bytes=candidate.free,
        file_count=len(look.files),
        left_out=[LeftOutOut(names=list(x.names), reason=x.reason) for x in look.left_out],
        licence=licence_out(record.licence) if record.licence else None,
        licence_class=record.licence.licence_class if record.licence else LicenceClass.UNKNOWN,
        licence_note=record.licence_note,
        architecture=look.shape.name,
        context_length=look.shape.context_length,
        gaps=list(look.gaps),
        warnings=list(look.warnings),
        decision=decision_out(candidate.decision),
        needs_approval=candidate.needs_approval,
    )

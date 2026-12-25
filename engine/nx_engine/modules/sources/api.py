"""Routes of `sources`. The app adds `/api/v1/sources` in front of each path."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from importlib.resources import files
from typing import Annotated, Any, Literal, cast

import anyio.from_thread
import anyio.to_thread
from fastapi import APIRouter, Query, Request, Response
from pydantic import Field, SecretStr

from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    DocumentPage,
    DocumentState,
    DocumentText,
    Sources,
)
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.sources.api_holding import SyncActivity, activity_info
from nx_engine.modules.sources.api_holding import router as holding_router
from nx_engine.modules.sources.api_readers import router as readers_router
from nx_engine.modules.sources.api_review import router as review_router
from nx_engine.modules.sources.api_sharing import NewSharing
from nx_engine.modules.sources.api_sharing import router as sharing_router
from nx_engine.modules.sources.connect import KINDS, InvalidInputError, find_kind
from nx_engine.modules.sources.connectors.base import PlaceKind
from nx_engine.modules.sources.extraction import WAITS
from nx_engine.modules.sources.languages import LANGUAGES, ReadingChoice
from nx_engine.modules.sources.models import PreviewRow, SourceRow, SyncEntryRow, SyncRow
from nx_engine.modules.sources.multipart import read_files
from nx_engine.modules.sources.ports import JobNow
from nx_engine.modules.sources.preview import Scope, type_label
from nx_engine.modules.sources.previews import PreviewState
from nx_engine.modules.sources.readers import FileGroup, ReaderKind
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.schedule import Every, Schedule
from nx_engine.modules.sources.service import KnownFiles, SourcesService
from nx_engine.modules.sources.sharing import TELLING_KINDS
from nx_engine.modules.sources.signin import SignIn, SignInState

router = APIRouter()
router.include_router(review_router)
router.include_router(readers_router)
router.include_router(holding_router)
router.include_router(sharing_router)


def _service() -> SourcesService:
    return cast(SourcesService, registry.get(Sources))


# What goes over the wire


class RulesModel(ContractModel):
    """Which files are wanted. An empty list means everything."""

    include: list[str] = Field(default_factory=list, max_length=200)
    exclude: list[str] = Field(default_factory=list, max_length=200)
    media_types: list[str] = Field(default_factory=list)


class SourceKindInfo(ContractModel):
    kind: str
    label: str
    settings_schema: dict[str, Any]
    secrets: list[str]
    can_sync: bool
    is_local: bool
    """Reading it needs no connection."""
    tells_access: bool
    """It says who may see each document. For other sources, a person has to enter it."""


class Guide(ContractModel):
    text: str


class AddressInfo(ContractModel):
    """A computer that the app connects to for a source, and to no other."""

    name: str
    """What the user sees and allows: the host, with the port when it is an unusual one."""
    host: str
    port: int
    is_internal: bool
    is_allowed: bool
    """The user, or the company, said yes to it."""


class PlaceInfo(ContractModel):
    """Something at a source that can be opened or chosen, such as a library or a folder."""

    id: str
    kind: PlaceKind
    name: str
    settings: dict[str, Any] | None
    """Save these to read this place. Null when it only leads to other places."""


class SignInInfo(ContractModel):
    """The sign-in of a person with Microsoft or Google, for a source that needs one."""

    state: SignInState
    account: str | None
    address: str | None
    """Open it in the browser of the user. Only while the app waits."""
    error: str | None
    next_step: str | None


class NewSignIn(ContractModel):
    session_only: bool = False
    """Forget the sign-in when the app closes, because the user said so."""


class SyncReport(ContractModel):
    """One run of a sync. The files are in `/syncs/{id}/entries`."""

    id: Id
    source_id: Id
    trigger: str
    state: str
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    counts: dict[str, Any]
    activity: SyncActivity | None
    """Null for uploads, and as long as nothing was new."""
    error: str | None
    error_next_step: str | None


class ScheduleModel(ContractModel):
    """When a source is synced by itself, by the clock of this computer."""

    every: Every = Every.NEVER
    at: str = "02:00"
    """Hours and minutes, for a day and a week."""
    weekday: int = Field(default=0, ge=0, le=6)
    """For a week. 0 is Monday."""


class ManyMissing(ContractModel):
    """So many files are missing at the source that only the user can say what happened."""

    kind: Literal["vanished"]
    gone: int
    known: int
    examples: list[str]
    sync_id: Id
    asked_at: UtcDatetime


class SourceInfo(ContractModel):
    id: Id
    project_id: Id
    name: str
    kind: str
    kind_label: str
    is_local: bool
    addresses: list[AddressInfo]
    """What the app connects to for this source. Empty when it needs no connection."""
    settings: dict[str, Any]
    rules: RulesModel
    reading: ReadingModel
    reader_problem: ReaderProblem | None
    schedule: ScheduleModel
    next_sync_at: UtcDatetime | None
    question: ManyMissing | None
    """The source waits for this answer. Until then, no document is marked as deleted."""
    created_at: UtcDatetime
    updated_at: UtcDatetime
    documents_by_state: dict[str, int]
    held: int
    """Documents and new versions that wait because they are unusual."""
    needs_audience: bool
    """It does not say who may see its documents, and nobody has entered it yet."""
    last_sync: SyncReport | None
    sync_now: JobNow | None
    """A sync that has not ended. Null when none was asked for or the last one is over."""


class ReadingModel(ContractModel):
    """How the files of a source are read. A change counts for files that are read later."""

    languages: list[str] = Field(default_factory=lambda: ["en"], max_length=20)
    """The languages of scanned pages, the most likely one first."""
    readers: dict[FileGroup, ReaderKind] | None = None
    """Which reader reads a group of file types, when it is not the usual one. In a change,
    `null` leaves them as they are."""


class LanguageInfo(ContractModel):
    code: str
    name: str


class ReaderProblem(ContractModel):
    """Why documents of a source wait, although nothing is wrong with them."""

    message: str
    next_step: str


class NewSource(ContractModel):
    project_id: Id
    name: str = Field(max_length=200)
    kind: str
    settings: dict[str, Any] = Field(default_factory=dict)
    rules: RulesModel = RulesModel()
    reading: ReadingModel = ReadingModel()
    secrets: dict[str, SecretStr] = Field(default_factory=dict)
    """Saved in the secret store of the operating system, and never sent back."""
    session_only: bool = False
    """Keep the secrets only until the app closes, because the user said so."""
    allow_addresses: list[str] = Field(default_factory=list, max_length=20)
    """The names of the addresses that the user saw, and said yes to."""
    sharing: NewSharing | None = None
    """Who may see its documents, for a source that does not say it."""


class SourceChange(ContractModel):
    """Only the fields that are given change."""

    name: str | None = Field(default=None, max_length=200)
    settings: dict[str, Any] | None = None
    rules: RulesModel | None = None
    reading: ReadingModel | None = None
    schedule: ScheduleModel | None = None
    known_files: KnownFiles | None = None
    """What happens to documents that new rules leave out. Asked for when there are any."""
    secrets: dict[str, SecretStr] = Field(default_factory=dict)
    session_only: bool = False
    allow_addresses: list[str] = Field(default_factory=list, max_length=20)
    """The names of the addresses that the user saw, and said yes to."""


class SyncEntry(ContractModel):
    """What happened to one file. Unchanged files are only counted."""

    id: Id
    kind: str
    path: str
    previous_path: str | None
    document_id: Id | None
    code: str | None
    message: str | None
    next_step: str | None


class PreviewCount(ContractModel):
    """What the rules of a source let in, as far as its list of files tells."""

    files: int
    """As many as the first sync reports as found."""
    size_bytes: int
    files_without_size: int
    left_out: int
    left_out_examples: list[str]
    types: list[TypeCount]
    skipped: list[SkippedCount]
    archives: int
    """What is in them is counted by the first sync."""
    pdfs_opened: int
    scans: int | None
    """An estimate, from the PDF files that were opened. Null when there was none to open."""


class TypeCount(ContractModel):
    media_type: str
    label: str
    files: int
    size_bytes: int


class SkippedCount(ContractModel):
    """Files that a sync cannot read, and why."""

    code: str
    message: str
    next_step: str
    files: int


class PreviewInfo(ContractModel):
    """The last look at a source. Nothing of it is a document yet."""

    id: Id
    source_id: Id
    job_id: str | None
    state: PreviewState
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    found: int
    """All files at the source, before any rule."""
    count: PreviewCount | None
    """With the rules of the source. Null until the look is finished."""
    error: str | None
    error_next_step: str | None


class NewSync(ContractModel):
    accept_gone: int = Field(default=0, ge=0)
    """The answer to the question about missing files: so many were really deleted."""


class JobStarted(ContractModel):
    job_id: str


class ConnectionWorks(ContractModel):
    works: bool = True


class NewUpload(ContractModel):
    project_id: Id


class UploadBatch(ContractModel):
    source_id: Id
    batch_id: Id


class FilesStored(ContractModel):
    stored: int


# Sources


@router.get("/kinds")
def list_kinds() -> list[SourceKindInfo]:
    """The kinds of source that can be connected, and what each needs to know."""
    return [
        SourceKindInfo(
            kind=name,
            label=kind.label,
            settings_schema=kind.settings.model_json_schema(),
            secrets=list(kind.secrets),
            can_sync=kind.open is not None,
            is_local=kind.is_local,
            tells_access=name in TELLING_KINDS,
        )
        for name, kind in KINDS.items()
    ]


@router.get("/kinds/{kind}/guide")
def get_guide(kind: str) -> Guide:
    """What an administrator has to set up at the source, as Markdown. The user passes it on."""
    find_kind(kind)
    file = files(__package__) / "guides" / f"{kind}.md"
    if not file.is_file():
        raise InvalidInputError("This kind of source needs no guide.", "Go on without it.")
    return Guide(text=file.read_text(encoding="utf-8"))


@router.get("/languages")
def list_languages() -> list[LanguageInfo]:
    """The languages in which scanned pages can be read."""
    return [LanguageInfo(code=code, name=name) for code, name in LANGUAGES.items()]


@router.get("/connections")
def list_connections(project_id: Id, page: PageQuery) -> Page[SourceInfo]:
    """The sources of a project, in the order they were added."""
    service = _service()
    found = service.list_sources(project_id, cursor=page.cursor, limit=page.limit)
    return Page(items=[_source(service, row) for row in found.items], next_cursor=found.next_cursor)


@router.post("/connections", status_code=201)
def add_connection(body: NewSource) -> SourceInfo:
    """Connect a source. Nothing is read before the first sync."""
    service = _service()
    row = service.create_source(
        body.project_id,
        body.name,
        body.kind,
        body.settings,
        rules=_rules(body.rules),
        reading=ReadingChoice.of(body.reading.languages, _readers(body.reading)),
        secrets={name: value.get_secret_value() for name, value in body.secrets.items()},
        session_only=body.session_only,
        allow_addresses=body.allow_addresses,
        entered=body.sharing.checked() if body.sharing is not None else None,
    )
    return _source(service, row)


@router.get("/connections/{source_id}")
def get_connection(source_id: Id) -> SourceInfo:
    """One source."""
    service = _service()
    return _source(service, service.get_source(source_id))


@router.patch("/connections/{source_id}")
def change_connection(source_id: Id, body: SourceChange) -> SourceInfo:
    """Change the name, the settings, the rules or the secrets of a source."""
    service = _service()
    reading = None
    if body.reading is not None:
        readers = _readers(body.reading)
        if readers is None:
            before = service.get_source(source_id).reading.get("settings") or {}
            readers = dict(ReadingChoice.from_dict(before).readers)
        reading = ReadingChoice.of(body.reading.languages, readers)
    row = service.update_source(
        source_id,
        name=body.name,
        settings=body.settings,
        rules=_rules(body.rules) if body.rules is not None else None,
        reading=reading,
        schedule=Schedule(**body.schedule.model_dump()) if body.schedule is not None else None,
        known_files=body.known_files,
        secrets={name: value.get_secret_value() for name, value in body.secrets.items()},
        session_only=body.session_only,
        allow_addresses=body.allow_addresses,
    )
    return _source(service, row)


@router.delete("/connections/{source_id}", status_code=204)
def remove_connection(source_id: Id) -> None:
    """End the connection. Files at the source and stored versions stay as they are."""
    _service().remove_source(source_id)


@router.post("/connections/{source_id}/check")
def check_connection(source_id: Id) -> ConnectionWorks:
    """Try the connection, without reading a file."""
    _service().check_source(source_id)
    return ConnectionWorks()


@router.get("/connections/{source_id}/places")
def list_places(
    source_id: Id,
    inside: Annotated[str | None, Query(max_length=1000)] = None,
    search: Annotated[str, Query(max_length=2000)] = "",
) -> list[PlaceInfo]:
    """What can be chosen at the source, one level at a time. Nothing is stored."""
    return [
        PlaceInfo(
            id=place.id,
            kind=place.kind,
            name=place.name,
            settings=dict(place.settings) if place.settings is not None else None,
        )
        for place in _service().list_places(source_id, inside, search)
    ]


@router.post(
    "/connections/{source_id}/sign-in",
    status_code=201,
    openapi_extra={"x-audit": ["sources.sign_in_started"]},
)
def start_sign_in(source_id: Id, body: NewSignIn | None = None) -> SignInInfo:
    """Wait for a person who signs in with Microsoft or Google in the browser."""
    session_only = body.session_only if body is not None else False
    return _sign_in(_service().start_sign_in(source_id, session_only=session_only))


@router.get("/connections/{source_id}/sign-in")
def get_sign_in(source_id: Id) -> SignInInfo:
    """Whether somebody is signed in for this source."""
    return _sign_in(_service().get_sign_in(source_id))


@router.post(
    "/connections/{source_id}/preview",
    status_code=202,
    openapi_extra={"x-audit": "Lists files and stores no document. The job log shows it."},
)
def start_preview(source_id: Id) -> PreviewInfo:
    """Look at what a sync would bring in, in the background. Nothing is brought in."""
    return _preview(_service(), _service().start_preview(source_id))


@router.get("/connections/{source_id}/preview")
def get_preview(source_id: Id) -> PreviewInfo | None:
    """The last look at a source, or nothing when there was none."""
    service = _service()
    row = service.get_preview(source_id)
    return _preview(service, row) if row is not None else None


@router.post(
    "/connections/{source_id}/preview/count",
    openapi_extra={"x-audit": "Changes nothing. It counts files with rules that are not saved."},
)
def count_scope(source_id: Id, body: RulesModel) -> PreviewCount:
    """What other rules would let in, before they are saved."""
    service = _service()
    row = service.get_preview(source_id)
    return _count(service.count_scope(source_id, _rules(body)), row.reasons if row else {})


@router.post(
    "/connections/{source_id}/read",
    status_code=202,
    openapi_extra={"x-right": "build", "x-audit": ["sources.documents_read"]},
)
def read_waiting(source_id: Id) -> JobStarted:
    """Read the documents that are stored and wait, for example until their reader is back."""
    service = _service()
    source = service.get_source(source_id)
    return JobStarted(job_id=service.start_reading(source.project_id, source.id))


@router.post("/connections/{source_id}/syncs", status_code=202)
def start_sync(source_id: Id, body: NewSync | None = None) -> JobStarted:
    """Bring the documents of a source up to date, in the background."""
    accept_gone = body.accept_gone if body is not None else 0
    return JobStarted(job_id=_service().start_sync(source_id, accept_gone=accept_gone))


@router.get("/connections/{source_id}/syncs")
def list_syncs(source_id: Id, page: PageQuery) -> Page[SyncReport]:
    """The reports of a source, newest first."""
    found = _service().list_syncs(source_id, cursor=page.cursor, limit=page.limit)
    return Page(items=[_sync(row) for row in found.items], next_cursor=found.next_cursor)


@router.get("/syncs/{sync_id}/entries")
def list_sync_entries(
    sync_id: Id, page: PageQuery, kind: str | None = None, code: str | None = None
) -> Page[SyncEntry]:
    """What a sync did to each file, for example `?kind=skipped`."""
    found = _service().list_sync_entries(
        sync_id, kind=kind, code=code, cursor=page.cursor, limit=page.limit
    )
    return Page(items=[_entry(row) for row in found.items], next_cursor=found.next_cursor)


# Uploads


@router.post("/uploads", status_code=201)
def start_uploads(body: NewUpload) -> UploadBatch:
    """Start a batch. Send each file to it, then finish it."""
    source_id, batch_id = _service().start_uploads(body.project_id)
    return UploadBatch(source_id=source_id, batch_id=batch_id)


@router.put(
    "/uploads/{source_id}/{batch_id}/file",
    status_code=204,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_file(
    source_id: Id,
    batch_id: Id,
    request: Request,
    path: Annotated[str, Query(description="Name of the file, with its folder if it has one")],
    modified_at: UtcDatetime | None = None,
) -> None:
    """Send one file as the body of the request. It is stored while it arrives."""
    stream = _BodyStream(request.stream())
    await anyio.to_thread.run_sync(
        lambda: _service().upload(source_id, batch_id, path, stream, modified_at=modified_at)
    )


@router.post(
    "/uploads/{source_id}/{batch_id}/files",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "files": {
                                "type": "array",
                                "items": {"type": "string", "format": "binary"},
                            }
                        },
                    }
                }
            },
        }
    },
)
async def upload_files(source_id: Id, batch_id: Id, request: Request) -> FilesStored:
    """Send files as a form. This is how the window of the desktop app sends them."""
    stream = _BodyStream(request.stream())
    content_type = request.headers.get("content-type", "")

    def store() -> int:
        count = 0
        for file in read_files(content_type, stream):
            _service().upload(source_id, batch_id, file.name, file.stream)
            count += 1
        return count

    return FilesStored(stored=await anyio.to_thread.run_sync(store))


@router.post("/uploads/{source_id}/{batch_id}/finish", status_code=202)
def finish_uploads(source_id: Id, batch_id: Id) -> JobStarted:
    """Make documents out of the files of a batch, in the background."""
    return JobStarted(job_id=_service().finish_uploads(source_id, batch_id))


# Documents


@router.get("/documents")
def list_documents(
    page: PageQuery,
    project_id: str | None = None,
    source_id: Annotated[list[Id], Query()] = [],  # noqa: B006 - FastAPI copies it
    state: Annotated[list[DocumentState], Query()] = [],  # noqa: B006
    folder: str | None = None,
    media_type: Annotated[list[str], Query()] = [],  # noqa: B006
    name_contains: str | None = None,
    is_access_known: bool | None = None,
) -> Page[Document]:
    """The documents of a project. Without `state` it lists them in every state."""
    wanted = DocumentFilter(
        project_id=project_id,
        source_ids=tuple(source_id),
        states=tuple(state),
        folder=folder,
        media_types=tuple(media_type),
        name_contains=name_contains,
        is_access_known=is_access_known,
    )
    found = _service().list_documents(wanted, cursor=page.cursor, limit=page.limit)
    return Page(items=list(found.items), next_cursor=found.next_cursor)


@router.get("/documents/{document_id}")
def get_document(document_id: Id, version: int | None = None) -> Document:
    """One document, in its newest version or in an older one."""
    return _service().get_document(document_id, version=version)


@router.get("/documents/{document_id}/text")
def get_document_text(document_id: Id, version: int | None = None) -> DocumentText:
    """The text with its passages, for a person to read, also when it is doubtful."""
    return _service().get_text(document_id, version=version, allow_unchecked=True)


@router.get("/documents/{document_id}/pages/{number}")
def get_document_page(document_id: Id, number: int, version: int | None = None) -> DocumentPage:
    """One page with its passages, for a person to read, also when it is doubtful."""
    return _service().get_page(document_id, number, version=version, allow_unchecked=True)


@router.get(
    "/documents/{document_id}/pages/{number}/image",
    responses={
        200: {"content": {"image/png": {}, "image/jpeg": {}, "image/webp": {}}},
        204: {"description": "This type of file has no page pictures"},
    },
    response_class=Response,
)
def get_page_image(
    document_id: Id,
    number: int,
    version: int | None = None,
    width: Annotated[int, Query(ge=50, le=4000)] = 1200,
) -> Response:
    """A picture of the page as a reader sees it."""
    image = _service().get_page_image(document_id, number, version=version, width=width)
    if image is None:
        return Response(status_code=204)
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    return Response(image.data, media_type=image.media_type, headers=headers)


# Helpers


class _BodyStream:
    """Lets a worker thread read the body of a request, block by block."""

    def __init__(self, chunks: AsyncIterator[bytes]) -> None:
        self._chunks = chunks
        self._left = b""
        self._ended = False

    def read(self, size: int = -1) -> bytes:
        while not self._ended and (size < 0 or len(self._left) < size):
            chunk = anyio.from_thread.run(self._next)
            if chunk is None:
                self._ended = True
            else:
                self._left += chunk
        if size < 0:
            size = len(self._left)
        data, self._left = self._left[:size], self._left[size:]
        return data

    async def _next(self) -> bytes | None:
        return await anext(self._chunks, None)


def _readers(model: ReadingModel) -> dict[str, str] | None:
    if model.readers is None:
        return None
    return {group.value: reader.value for group, reader in model.readers.items()}


def _rules(model: RulesModel) -> Rules:
    return Rules.from_dict(model.model_dump())


def _sign_in(found: SignIn) -> SignInInfo:
    return SignInInfo(
        state=found.state,
        account=found.account,
        address=found.address,
        error=found.error,
        next_step=found.next_step,
    )


def _source(service: SourcesService, row: SourceRow) -> SourceInfo:
    syncs = service.list_syncs(row.id, limit=1).items
    return SourceInfo(
        id=row.id,
        project_id=row.project_id,
        name=row.name,
        kind=row.kind,
        kind_label=KINDS[row.kind].label if row.kind in KINDS else row.kind,
        is_local=row.kind not in KINDS or KINDS[row.kind].is_local,
        addresses=[
            AddressInfo(
                name=address.name,
                host=address.host,
                port=address.port,
                is_internal=address.internal,
                is_allowed=allowed,
            )
            for address, allowed in service.connections.addresses(row)
        ],
        settings=row.settings,
        rules=RulesModel(**row.rules),
        reading=ReadingModel(**ReadingChoice.from_dict(row.reading.get("settings", {})).as_dict()),
        reader_problem=ReaderProblem(**waits) if (waits := row.reading.get(WAITS)) else None,
        schedule=ScheduleModel(**Schedule.from_dict(row.schedule).as_dict()),
        next_sync_at=row.next_sync_at,
        question=ManyMissing(**row.question) if row.question else None,
        created_at=row.created_at,
        updated_at=row.updated_at,
        documents_by_state=service.count_by_state(row.project_id, row.id),
        held=service.holding.count(row.project_id, row.id),
        needs_audience=service.sharing.needs_audience(row),
        last_sync=_sync(syncs[0]) if syncs else None,
        sync_now=service.sync_now(row),
    )


def _preview(service: SourcesService, row: PreviewRow) -> PreviewInfo:
    is_finished = row.state == PreviewState.FINISHED
    return PreviewInfo(
        id=row.id,
        source_id=row.source_id,
        job_id=row.job_id,
        state=PreviewState(row.state),
        started_at=row.started_at,
        finished_at=row.finished_at,
        found=row.found,
        count=_count(service.count_scope(row.source_id), row.reasons) if is_finished else None,
        error=row.error,
        error_next_step=row.error_next_step,
    )


def _count(scope: Scope, reasons: Mapping[str, Mapping[str, str]]) -> PreviewCount:
    return PreviewCount(
        files=scope.files,
        size_bytes=scope.size_bytes,
        files_without_size=scope.without_size,
        left_out=scope.left_out,
        left_out_examples=scope.left_out_examples,
        types=[
            TypeCount(
                media_type=found.media_type,
                label=type_label(found.media_type),
                files=found.files,
                size_bytes=found.size_bytes,
            )
            for found in sorted(scope.types.values(), key=lambda found: -found.files)
        ],
        skipped=[
            SkippedCount(files=files, **reasons[code])
            for code, files in scope.skipped.most_common()
        ],
        archives=scope.archives,
        pdfs_opened=scope.sampled,
        scans=scope.scans,
    )


def _sync(row: SyncRow) -> SyncReport:
    return SyncReport(
        id=row.id,
        source_id=row.source_id,
        trigger=row.trigger,
        state=row.state,
        started_at=row.started_at,
        finished_at=row.finished_at,
        counts=row.counts,
        activity=activity_info(row.activity),
        error=row.error,
        error_next_step=row.error_next_step,
    )


def _entry(row: SyncEntryRow) -> SyncEntry:
    return SyncEntry(
        id=row.id,
        kind=row.kind,
        path=row.path,
        previous_path=row.previous_path,
        document_id=row.document_id,
        code=row.code,
        message=row.message,
        next_step=row.next_step,
    )


__all__ = ["router"]

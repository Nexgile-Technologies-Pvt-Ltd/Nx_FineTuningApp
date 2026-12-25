"""Routes of `sources`. The app adds `/api/v1/sources` in front of each path."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any, cast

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
from nx_engine.modules.sources.connect import KINDS
from nx_engine.modules.sources.languages import LANGUAGES, ReadingChoice
from nx_engine.modules.sources.models import SourceRow, SyncEntryRow, SyncRow
from nx_engine.modules.sources.multipart import read_files
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.service import SourcesService

router = APIRouter()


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


class SyncReport(ContractModel):
    """One run of a sync. The files are in `/syncs/{id}/entries`."""

    id: Id
    source_id: Id
    trigger: str
    state: str
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    counts: dict[str, Any]
    error: str | None
    error_next_step: str | None


class SourceInfo(ContractModel):
    id: Id
    project_id: Id
    name: str
    kind: str
    kind_label: str
    settings: dict[str, Any]
    rules: RulesModel
    reading: ReadingModel
    created_at: UtcDatetime
    updated_at: UtcDatetime
    documents_by_state: dict[str, int]
    last_sync: SyncReport | None


class ReadingModel(ContractModel):
    """How the files of a source are read. A change counts for files that are read later."""

    languages: list[str] = Field(default_factory=lambda: ["en"], max_length=20)
    """The languages of scanned pages, the most likely one first."""


class LanguageInfo(ContractModel):
    code: str
    name: str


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


class SourceChange(ContractModel):
    """Only the fields that are given change."""

    name: str | None = Field(default=None, max_length=200)
    settings: dict[str, Any] | None = None
    rules: RulesModel | None = None
    reading: ReadingModel | None = None
    secrets: dict[str, SecretStr] = Field(default_factory=dict)
    session_only: bool = False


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
        )
        for name, kind in KINDS.items()
    ]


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
        reading=ReadingChoice.of(body.reading.languages),
        secrets={name: value.get_secret_value() for name, value in body.secrets.items()},
        session_only=body.session_only,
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
    row = service.update_source(
        source_id,
        name=body.name,
        settings=body.settings,
        rules=_rules(body.rules) if body.rules is not None else None,
        reading=ReadingChoice.of(body.reading.languages) if body.reading is not None else None,
        secrets={name: value.get_secret_value() for name, value in body.secrets.items()},
        session_only=body.session_only,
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


@router.post("/connections/{source_id}/syncs", status_code=202)
def start_sync(source_id: Id) -> JobStarted:
    """Bring the documents of a source up to date, in the background."""
    return JobStarted(job_id=_service().start_sync(source_id))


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
) -> Page[Document]:
    """The documents of a project. Without `state` it lists them in every state."""
    wanted = DocumentFilter(
        project_id=project_id,
        source_ids=tuple(source_id),
        states=tuple(state),
        folder=folder,
        media_types=tuple(media_type),
        name_contains=name_contains,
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


def _rules(model: RulesModel) -> Rules:
    return Rules.from_dict(model.model_dump())


def _source(service: SourcesService, row: SourceRow) -> SourceInfo:
    syncs = service.list_syncs(row.id, limit=1).items
    return SourceInfo(
        id=row.id,
        project_id=row.project_id,
        name=row.name,
        kind=row.kind,
        kind_label=KINDS[row.kind].label if row.kind in KINDS else row.kind,
        settings=row.settings,
        rules=RulesModel(**row.rules),
        reading=ReadingModel(**ReadingChoice.from_dict(row.reading.get("settings", {})).as_dict()),
        created_at=row.created_at,
        updated_at=row.updated_at,
        documents_by_state=service.count_by_state(row.project_id, row.id),
        last_sync=_sync(syncs[0]) if syncs else None,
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

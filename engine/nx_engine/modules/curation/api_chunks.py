"""Routes for chunks, below `/api/v1/curation/chunks`."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.curation import (
    Chunk,
    ChunkFilter,
    ChunkFlag,
    ChunkKind,
    InvalidFilterError,
    StaleReason,
)
from nx_engine.contracts.sources import DocumentNotFoundError, Sources, TextNotAvailableError
from nx_engine.core import registry
from nx_engine.core.errors import InvalidError
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from .api_shared import CurationProject, CurationRun, logs, run_info, service
from .chunking.cut import MAX_SIZE, MIN_SIZE, ChunkSettings, CutMethod
from .chunks import SetState, Sizes, Waiting, measure, read_settings
from .models import ChunkSetRow
from .runs import RunKind
from .screening import DocumentHeldError

router = APIRouter()

ProjectId = Annotated[str, Query(min_length=1)]

FLAGS = {
    ChunkFlag.REDACTION_HARMS_TEXT: "A sentence says little after the redaction",
    ChunkFlag.PERSONAL_DATA_NOT_CHECKED: "Personal data cannot be found in this language",
    ChunkFlag.NO_HEADINGS: "No headings, so it was cut by size",
}
WAITING = {
    Waiting.HELD: "On hold because of personal data",
    Waiting.NOT_SORTED: "Without a category",
    Waiting.COPY: "Removed as a duplicate",
    Waiting.NOT_READABLE: "Text cannot be read now",
    Waiting.NO_TEXT: "Without text",
    Waiting.ORIGINAL_DELETED: "Original deleted, so it cannot be cut again",
}
STALE = {
    StaleReason.REDACTION_RULES_CHANGED: "Rules for personal data changed",
    StaleReason.CATEGORY_CHANGED: "Category changed",
    StaleReason.DOCUMENT_CHANGED: "Newer version of the document",
    StaleReason.DOCUMENT_WITHDRAWN: "Document may not be used any more",
}


# What goes over the wire


class ChunkSettingsModel(ContractModel):
    method: CutMethod
    size: int
    """Largest size in tokens, from 50 to 8,000."""
    overlap: int
    """Tokens that a chunk repeats from the one before. At most half of the size."""
    smallest: int | None = None
    """A smaller rest joins its neighbour. `null` means a tenth of the size."""


class ChunkSizeBar(ContractModel):
    first: int
    last: int
    chunks: int


class ChunkSizes(ContractModel):
    """How large the chunks are, in tokens. The app estimates tokens from the letters."""

    chunks: int
    tokens: int
    smallest: int
    median: int
    largest: int
    above_size: int
    bars: list[ChunkSizeBar]


class ChunkSetInfo(ContractModel):
    id: Id
    number: int
    settings: ChunkSettingsModel
    finished_at: UtcDatetime
    sizes: ChunkSizes


class ChunkReasonCount(ContractModel):
    reason: str
    title: str
    count: int


class ChunkOverview(ContractModel):
    settings: ChunkSettingsModel
    """What the user chose last."""
    smallest_size: int
    largest_size: int
    current: ChunkSetInfo | None
    """The set that datasets use."""
    older: list[ChunkSetInfo]
    documents: int
    chunks: int
    """Chunks that may be used now."""
    to_cut: int
    """Documents that are new or have changed since the last run."""
    out_of_date: list[ChunkReasonCount]
    """Documents whose chunks are not used any more until the next run."""
    left_out: list[ChunkReasonCount]
    """Documents that give no chunks."""
    no_headings: int
    no_original: int
    """Documents in use whose original was deleted. Other settings leave them without chunks."""
    run: CurationRun | None


class ChunkRunStart(ContractModel):
    project_id: str = Field(min_length=1)
    settings: ChunkSettingsModel


class ChunkPreviewRequest(ContractModel):
    project_id: str = Field(min_length=1)
    settings: ChunkSettingsModel
    document_id: Id | None = None
    """The document whose chunks are shown. The first one when left out."""


class ChunkFlagInfo(ContractModel):
    flag: ChunkFlag
    title: str


class ChunkInfo(ContractModel):
    """A passage for training. The text is redacted."""

    id: str
    document_id: str
    document_name: str
    document_version: str
    ordinal: int
    text: str
    repeated_chars: int
    """Characters at the start that repeat the chunk before or a heading."""
    token_count: int
    kind: ChunkKind
    heading_path: list[str]
    first_page: int | None
    last_page: int | None
    category_name: str | None
    language: str | None
    redactions: dict[str, int]
    flags: list[ChunkFlagInfo]


class ChunkPreviewDocument(ContractModel):
    id: Id
    name: str
    sizes: list[int]
    """The size of each chunk in tokens."""
    fell_back_to_window: bool


class ChunkPreview(ContractModel):
    """What the settings would do. Nothing is stored."""

    documents: list[ChunkPreviewDocument]
    usable: int
    """Documents that a run would cut."""
    sizes: ChunkSizes
    shown_document_id: Id | None
    chunks: list[ChunkInfo]
    """At most 30."""


class ChunkDetails(ContractModel):
    chunk: ChunkInfo
    before: str
    """The redacted text before the passage, in the version that was cut."""
    after: str
    document_path: str | None
    """`null` when the document is not in the workspace any more."""
    source_name: str | None
    held: bool
    """The document is on hold by now, so the text around it is not shown."""
    out_of_date: list[ChunkReasonCount]


class ChunkDataset(ContractModel):
    """A dataset version that was made from chunks."""

    dataset_version_id: str
    name: str
    chunks: int
    out_of_date: list[ChunkReasonCount]
    """Empty when all of its chunks are as they would be today."""


@router.get("")
def get_chunk_overview(project_id: ProjectId) -> ChunkOverview:
    """The set in use, its sizes, and whether it is up to date."""
    here = service()
    sets = here.chunks.sets(project_id)
    state = here.chunks.state(project_id)
    run = here.runs.latest(RunKind.CHUNKS, project_id)
    return ChunkOverview(
        settings=_settings(here.chunks.settings(project_id)),
        smallest_size=MIN_SIZE,
        largest_size=MAX_SIZE,
        current=_set(sets[0]) if sets else None,
        older=[_set(row) for row in sets[1:]],
        documents=state.documents,
        chunks=state.chunks,
        to_cut=state.to_cut,
        out_of_date=_stale(state),
        left_out=[
            ChunkReasonCount(reason=reason, title=title, count=state.waiting[reason])
            for reason, title in WAITING.items()
            if state.waiting.get(reason)
        ],
        no_headings=state.no_headings,
        no_original=state.no_original,
        run=None if run is None else run_info(run),
    )


@router.post(
    "/preview",
    openapi_extra={"x-audit": "Changes nothing: it cuts some documents and stores no result."},
)
def preview_chunks(body: ChunkPreviewRequest) -> ChunkPreview:
    """Cut up to 20 documents with these settings, and show what comes out."""
    chosen = read_settings(body.settings.model_dump())
    preview = service().chunks.preview(body.project_id, chosen, body.document_id)
    return ChunkPreview(
        documents=[
            ChunkPreviewDocument(
                id=row.id,
                name=row.name,
                sizes=list(row.sizes),
                fell_back_to_window=row.fell_back_to_window,
            )
            for row in preview.documents
        ],
        usable=preview.usable,
        sizes=_sizes(preview.sizes),
        shown_document_id=preview.shown_document_id,
        chunks=[_info(chunk) for chunk in preview.chunks],
    )


@router.post(
    "/runs",
    status_code=202,
    openapi_extra=logs("curation.settings_changed", "curation.chunks_cut"),
)
def start_chunks(body: ChunkRunStart) -> CurationRun:
    """Cut every document that has no chunks with these settings yet."""
    here = service()
    here.chunks.save_settings(body.project_id, read_settings(body.settings.model_dump()))
    return run_info(here.runs.start(RunKind.CHUNKS, body.project_id))


@router.post("/runs/repeat", status_code=202, openapi_extra=logs("curation.chunks_cut"))
def repeat_chunks(body: CurationProject) -> CurationRun:
    """Bring the set in use up to date, with the settings that it has."""
    return run_info(service().runs.start(RunKind.CHUNKS, body.project_id))


@router.get("/items")
def list_chunks(
    project_id: ProjectId,
    page: PageQuery,
    chunk_set_id: Id | None = None,
    document_id: Id | None = None,
    category_id: Id | None = None,
    kind: ChunkKind | None = None,
    flag: ChunkFlag | None = None,
    first_size: Annotated[int, Query(ge=0)] = 0,
    last_size: Annotated[int | None, Query(ge=0)] = None,
) -> Page[ChunkInfo]:
    """The chunks that may be used now, by document and place."""
    wanted = ChunkFilter(
        project_id=project_id,
        chunk_set_id=chunk_set_id,
        document_ids=(document_id,) if document_id else (),
        category_ids=(category_id,) if category_id else (),
        kinds=(kind,) if kind else (),
        cursor=page.cursor,
        limit=page.limit,
    )
    sizes = None if last_size is None else (first_size, last_size)
    try:
        found = service().chunks.list_chunks(wanted, only=flag, sizes=sizes)
    except InvalidFilterError as error:
        raise InvalidError(error.detail, next_step=error.next_step, code=error.code) from error
    return Page(items=[_info(chunk) for chunk in found.items], next_cursor=found.next_cursor)


@router.get("/items/{chunk_id}")
def get_chunk(chunk_id: Id) -> ChunkDetails:
    """One chunk with the text around it, also when it is not in use any more."""
    here = service().chunks
    chunk = here.get_chunk(chunk_id)
    before = after = ""
    held = False
    try:
        chunk, before, after = here.context(chunk_id)
    except DocumentHeldError:
        held = True
    except (DocumentNotFoundError, TextNotAvailableError):
        pass  # only the chunk itself is left
    try:
        document = registry.get(Sources).get_document(chunk.document_id)
    except DocumentNotFoundError:
        document = None
    reasons = here.get_stale_chunks([chunk_id]).get(chunk_id, ())
    return ChunkDetails(
        chunk=_info(chunk),
        before=before,
        after=after,
        document_path=document.path if document else None,
        source_name=document.source_name if document else None,
        held=held,
        out_of_date=[ChunkReasonCount(reason=r, title=STALE[r], count=1) for r in reasons],
    )


@router.get("/datasets")
def list_affected_datasets(project_id: ProjectId) -> list[ChunkDataset]:
    """The datasets made from these chunks, and what changed since then."""
    return [
        ChunkDataset(
            dataset_version_id=row.dataset_version_id,
            name=row.name,
            chunks=row.chunks,
            out_of_date=[
                ChunkReasonCount(reason=reason, title=title, count=row.stale[reason])
                for reason, title in STALE.items()
                if row.stale.get(reason)
            ],
        )
        for row in service().chunks.datasets(project_id)
    ]


# From rows to the wire


def _settings(now: ChunkSettings) -> ChunkSettingsModel:
    return ChunkSettingsModel(
        method=now.method, size=now.size, overlap=now.overlap, smallest=now.smallest_size
    )


def _sizes(sizes: Sizes) -> ChunkSizes:
    return ChunkSizes(
        chunks=sizes.chunks,
        tokens=sizes.tokens,
        smallest=sizes.smallest,
        median=sizes.median,
        largest=sizes.largest,
        above_size=sizes.above_size,
        bars=[ChunkSizeBar(first=a, last=b, chunks=count) for a, b, count in sizes.bars],
    )


def _set(row: ChunkSetRow) -> ChunkSetInfo:
    chosen = read_settings(row.settings)
    return ChunkSetInfo(
        id=row.id,
        number=row.number,
        settings=_settings(chosen),
        finished_at=row.finished_at,
        sizes=_sizes(measure({size: count for size, count in row.sizes}, chosen.size)),
    )


def _stale(state: SetState) -> list[ChunkReasonCount]:
    return [
        ChunkReasonCount(reason=reason, title=title, count=state.stale[reason])
        for reason, title in STALE.items()
        if state.stale.get(reason)
    ]


def _info(chunk: Chunk) -> ChunkInfo:
    return ChunkInfo(
        id=chunk.id,
        document_id=chunk.document_id,
        document_name=chunk.document_name,
        document_version=chunk.document_version,
        ordinal=chunk.ordinal,
        text=chunk.text,
        repeated_chars=chunk.repeated_chars,
        token_count=chunk.token_count,
        kind=chunk.kind,
        heading_path=list(chunk.heading_path),
        first_page=chunk.position.first_page,
        last_page=chunk.position.last_page,
        category_name=chunk.category_name,
        language=chunk.language,
        redactions=dict(chunk.redactions),
        flags=[ChunkFlagInfo(flag=flag, title=FLAGS[flag]) for flag in chunk.flags],
    )

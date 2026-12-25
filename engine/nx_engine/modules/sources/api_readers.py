"""Routes for the readers: which ones there are, the server, and comparing two of them (SRC-11)."""

from __future__ import annotations

from typing import Any, cast

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.sources import DocumentText, Sources
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.sources.comparison import MOST, Compared, ComparisonState
from nx_engine.modules.sources.models import ComparisonRow, ReaderServerRow
from nx_engine.modules.sources.reader_server import ReaderServer
from nx_engine.modules.sources.readers import (
    GROUP_LABELS,
    READERS,
    WITHOUT_PLACES,
    FileGroup,
    ReaderAbout,
    ReaderKind,
)
from nx_engine.modules.sources.reading import as_text
from nx_engine.modules.sources.service import SourcesService

router = APIRouter()


def _service() -> SourcesService:
    return cast(SourcesService, registry.get(Sources))


_LOOK = {"x-right": "look"}
_READ = {"x-right": "read_content"}


def _changes(action: str, right: str = "build") -> dict[str, Any]:
    return {"x-right": right, "x-audit": [f"sources.{action}"]}


class FileGroupInfo(ContractModel):
    group: FileGroup
    label: str


class ReaderInfo(ContractModel):
    """One of the readers that a source can use."""

    kind: ReaderKind
    label: str
    summary: str
    reads: list[FileGroup]
    works_offline: bool
    """No document leaves this computer, or the server that the app runs on."""
    gives_places: bool
    """It says where on a page a text stands."""
    gaps: list[str]
    stops_working: list[str]
    """What the app cannot do with the documents that it reads."""
    is_ready: bool
    not_ready: str | None
    """What is missing, for a person."""


class ReaderServerInfo(ContractModel):
    address: str
    is_inside: bool
    """In the network of the company, and not on the internet."""
    version: str
    confirmed_by: str
    confirmed_at: UtcDatetime
    source_count: int
    """How many sources send documents to it."""


class ReadersInfo(ContractModel):
    readers: list[ReaderInfo]
    groups: list[FileGroupInfo]
    usual: ReaderKind
    """What reads a file when nobody has chosen another reader."""
    server: ReaderServerInfo | None


class ReaderServerChange(ContractModel):
    address: str = Field(max_length=500)
    """For example `https://tika.company.example`."""
    is_inside: bool = True
    confirmed: bool = False
    """A person was told that whole documents are sent to this address, and said yes."""


class ReadAgainResult(ContractModel):
    document_count: int
    job_id: str | None


class NewComparison(ContractModel):
    project_id: Id
    document_ids: list[Id] = Field(min_length=1, max_length=MOST)
    readers: list[ReaderKind] = Field(min_length=2, max_length=2)


class ComparedSide(ContractModel):
    """What one reader made of one document."""

    reader: ReaderKind
    parser: str
    problem: str | None
    has_text: bool
    seconds: float
    confidence: float | None
    page_count: int
    word_count: int
    heading_count: int
    table_count: int
    cell_count: int
    field_count: int
    has_places: bool


class ComparedDocument(ContractModel):
    document_id: str
    name: str
    version: int
    sides: list[ComparedSide]
    """In the order of the readers. One that is still missing has not been read yet."""
    same_words: float | None
    """The share of the words that both readers found."""


class ComparisonInfo(ContractModel):
    id: str
    project_id: str
    readers: list[ReaderKind]
    state: ComparisonState
    job_id: str | None
    made_by: str
    made_at: UtcDatetime
    documents: list[ComparedDocument]


class ComparedText(ContractModel):
    reader: ReaderKind
    text: DocumentText | None
    """`None` when this reader found none."""


@router.get("/readers", openapi_extra=_LOOK)
def list_readers() -> ReadersInfo:
    """What can read the files of a source, and what each reader does not do."""
    server = _service().server
    row = server.now()
    return ReadersInfo(
        readers=[_reader(about, row) for about in READERS.values()],
        groups=[FileGroupInfo(group=group, label=label) for group, label in GROUP_LABELS.items()],
        usual=ReaderKind.DOCUMENTS,
        server=_server(server, row) if row is not None else None,
    )


@router.put(
    "/readers/server", openapi_extra=_changes("reader_server_connected", "manage everywhere")
)
def connect_reader_server(body: ReaderServerChange) -> ReaderServerInfo:
    """Let sources send documents to a Tika server. It is saved when the server answers."""
    server = _service().server
    row = server.connect(body.address, is_inside=body.is_inside, confirmed=body.confirmed)
    return _server(server, row)


@router.delete(
    "/readers/server",
    status_code=204,
    openapi_extra=_changes("reader_server_disconnected", "manage everywhere"),
)
def disconnect_reader_server() -> None:
    """Nothing is sent to the server any more. Documents that need it wait."""
    _service().server.disconnect()


@router.post(
    "/connections/{source_id}/read-again",
    status_code=202,
    openapi_extra=_changes("document_read_again"),
)
def read_source_again(source_id: Id) -> ReadAgainResult:
    """Read the documents of a source again, with the readers and languages it has now."""
    result = _service().review.read_source_again(source_id)
    return ReadAgainResult(document_count=result.done, job_id=result.job_id)


@router.get("/comparisons", openapi_extra=_LOOK)
def list_comparisons(project_id: Id) -> list[ComparisonInfo]:
    """The last comparisons of a project, the newest first."""
    return [_comparison(row) for row in _service().comparisons.of_project(project_id)]


@router.post("/comparisons", status_code=202, openapi_extra=_changes("readers_compared"))
def compare_readers(body: NewComparison) -> ComparisonInfo:
    """Read some documents with two readers. The documents do not change."""
    row = _service().comparisons.start(body.project_id, body.document_ids, body.readers)
    return _comparison(row)


@router.get("/comparisons/{comparison_id}", openapi_extra=_LOOK)
def get_comparison(comparison_id: Id) -> ComparisonInfo:
    """What each reader found, in numbers."""
    return _comparison(_service().comparisons.get(comparison_id))


@router.get("/comparisons/{comparison_id}/documents/{document_id}", openapi_extra=_READ)
def get_compared_texts(comparison_id: Id, document_id: Id) -> list[ComparedText]:
    """The texts of one document, as each reader found them."""
    comparisons = _service().comparisons
    row, texts = comparisons.get(comparison_id), comparisons.texts(comparison_id, document_id)
    about = next(Compared.of(raw) for raw in row.documents if raw["id"] == document_id)
    return [
        ComparedText(
            reader=ReaderKind(kind),
            text=as_text(
                texts[kind],
                document_id=document_id,
                version=about.version,
                digest=about.digest,
                corrected=False,
            )
            if kind in texts
            else None,
        )
        for kind in row.readers
    ]


def _reader(about: ReaderAbout, server: ReaderServerRow | None) -> ReaderInfo:
    not_ready = None
    if about.kind is ReaderKind.SERVER and server is None:
        not_ready = "No server is set up."
    elif about.kind is ReaderKind.DOCUMENTS and not _has_document_reader():
        not_ready = "The add-on is not installed. You find it under Compute, Add-on packs."
    return ReaderInfo(
        kind=about.kind,
        label=about.label,
        summary=about.summary,
        reads=[group for group in FileGroup if group in about.reads],
        works_offline=about.works_offline,
        gives_places=about.gives_places,
        gaps=list(about.gaps),
        stops_working=[] if about.gives_places else list(WITHOUT_PLACES),
        is_ready=not_ready is None,
        not_ready=not_ready,
    )


def _has_document_reader() -> bool:
    from nx_engine.modules.sources import wiring

    return wiring.has_document_reader()


def _server(server: ReaderServer, row: ReaderServerRow) -> ReaderServerInfo:
    return ReaderServerInfo(
        address=row.address,
        is_inside=row.is_inside,
        version=row.version,
        confirmed_by=row.confirmed_by,
        confirmed_at=row.confirmed_at,
        source_count=server.used_by(),
    )


def _comparison(row: ComparisonRow) -> ComparisonInfo:
    return ComparisonInfo(
        id=row.id,
        project_id=row.project_id,
        readers=[ReaderKind(kind) for kind in row.readers],
        state=ComparisonState(row.state),
        job_id=row.job_id,
        made_by=row.made_by,
        made_at=row.made_at,
        documents=[_compared(Compared.of(raw), row.readers) for raw in row.documents],
    )


def _compared(about: Compared, readers: list[str]) -> ComparedDocument:
    return ComparedDocument(
        document_id=about.id,
        name=about.name,
        version=about.version,
        same_words=about.same_words,
        sides=[
            ComparedSide(
                reader=ReaderKind(kind),
                parser=side.parser,
                problem=side.problem,
                has_text=side.settings_key is not None,
                seconds=side.seconds,
                confidence=side.confidence,
                page_count=side.pages,
                word_count=side.words,
                heading_count=side.headings,
                table_count=side.tables,
                cell_count=side.cells,
                field_count=side.fields,
                has_places=side.has_places,
            )
            for kind in readers
            if (side := about.sides.get(kind)) is not None
        ],
    )

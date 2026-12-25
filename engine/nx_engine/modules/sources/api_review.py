"""Routes for documents that a person has to look at. ``api.py`` adds them to the others."""

from __future__ import annotations

from typing import Any, Literal, cast

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.sources import Document, Sources
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.sources import corrections
from nx_engine.modules.sources.corrections import Change, Correction, Match, changed_cells
from nx_engine.modules.sources.models import DecisionRow
from nx_engine.modules.sources.readers import ReaderKind
from nx_engine.modules.sources.review import WORDS, DecisionKind, HowToRead, Queue
from nx_engine.modules.sources.service import SourcesService

router = APIRouter()


def _service() -> SourcesService:
    return cast(SourcesService, registry.get(Sources))


def _changes(action: str) -> dict[str, Any]:
    return {"x-right": "build", "x-audit": [f"sources.{action}"]}


_LOOK = {"x-right": "look"}
_READ = {"x-right": "read_content"}


class ReviewGroup(ContractModel):
    """Documents that wait for the same reason."""

    code: str
    title: str
    count: int
    can_accept: bool
    """They have a text that could be right."""


class ReviewQueue(ContractModel):
    waiting: int
    ready: int
    """Documents of the project that can be used."""
    reading: int
    """Documents that wait to be read, or are read now."""
    groups: list[ReviewGroup]
    limit: float
    """Below this confidence, a person has to look at a text."""
    lines: list[str]
    """The model lines that go on without the waiting documents."""
    as_of: UtcDatetime
    """Send this with a decision about several documents."""


class ReviewLimit(ContractModel):
    project_id: str
    limit: float = Field(ge=0, le=1)


class ReadAgain(ContractModel):
    languages: list[str]
    force_ocr: bool = False
    """Read every page as a picture, also when the file has its own text."""
    seconds: int = Field(default=600, ge=60, le=86_400)
    """The time limit for the whole file."""
    reader: ReaderKind | None = None
    """Another reader than the source uses, for this document only."""


class GroupDecision(ContractModel):
    """Give `code` for a whole group, or `document_ids` for the ones that were chosen."""

    project_id: str
    kind: Literal[DecisionKind.ACCEPT, DecisionKind.EXCLUDE, DecisionKind.READ_AGAIN]
    as_of: UtcDatetime
    code: str | None = None
    document_ids: list[Id] = Field(default_factory=list, max_length=1000)
    reason: str = ""
    """Why they are left out."""
    how: ReadAgain | None = None


class GroupResult(ContractModel):
    done: int
    not_done: int
    """They changed after you had looked, so they still wait."""
    job_id: str | None


class CellText(ContractModel):
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    text: str = Field(max_length=corrections.MAX_PASSAGE_LENGTH)


class TextChange(ContractModel):
    """What a person changed in one passage."""

    kind: corrections.ChangeKind
    page: int
    before: str | None
    after: str | None


class EarlierCorrection(TextChange):
    """A correction of an earlier text of this document."""

    passage_id: str | None
    """The passage in the text of now. For added text, the one before it."""
    fits: bool
    """The text of now has exactly the words that were corrected then."""
    is_done: bool
    """The text of now is right already at this place."""
    cells: list[CellText]
    """For a table: only the cells that were corrected."""


class ReviewInfo(ContractModel):
    text_id: str | None
    """Send this with a decision, so that it is about the text that you saw."""
    code: str | None
    can: list[DecisionKind]
    earlier: list[EarlierCorrection]
    how: ReadAgain
    """How the document was read, or is read the next time."""
    is_reading: bool


class Decision(ContractModel):
    id: str
    kind: DecisionKind
    about: str | None
    """Why the document waited."""
    reason: str | None
    how: ReadAgain | None
    outcome: str | None
    version: int
    new_version: int
    made_by: str
    made_at: UtcDatetime


class AcceptText(ContractModel):
    text_id: str


class PassageText(ContractModel):
    passage_id: str
    text: str = Field(max_length=corrections.MAX_PASSAGE_LENGTH)


class PassageCells(ContractModel):
    passage_id: str
    cells: list[CellText] = Field(max_length=10_000)


class AddedText(ContractModel):
    page: int = Field(ge=1)
    after: str | None = None
    """The passage before it. Without one, the text comes first on its page."""
    text: str = Field(max_length=corrections.MAX_PASSAGE_LENGTH)


class CorrectText(ContractModel):
    text_id: str
    texts: list[PassageText] = Field(default_factory=list, max_length=5000)
    tables: list[PassageCells] = Field(default_factory=list, max_length=500)
    removed: list[str] = Field(default_factory=list, max_length=5000)
    added: list[AddedText] = Field(default_factory=list, max_length=500)


class ExcludeDocument(ContractModel):
    reason: str


class Included(ContractModel):
    job_id: str | None
    """Set when the document is read first."""


class ReadingStarted(ContractModel):
    job_id: str


# The queue


@router.get("/review", openapi_extra=_LOOK)
def get_review_queue(project_id: str) -> ReviewQueue:
    """How many documents wait for a person, why, and which model lines go on without them."""
    return _queue(_service().review.queue(project_id))


@router.get("/review/documents", openapi_extra=_READ)
def list_waiting_documents(
    project_id: str,
    page: PageQuery,
    code: str | None = None,
    source_id: str | None = None,
) -> Page[Document]:
    """The documents that wait. The cursor is the ID of a document, so `?cursor=<id>&limit=1`
    gives the next one after it."""
    found = _service().list_waiting(
        project_id, code=code, source_id=source_id, cursor=page.cursor, limit=page.limit
    )
    return Page(items=list(found.items), next_cursor=found.next_cursor)


@router.put("/review/limit", openapi_extra=_changes("review_limit_changed"))
def set_review_limit(body: ReviewLimit) -> ReviewQueue:
    """Change the limit for low confidence. It counts at once, also for documents that are ready.
    Only what a person has accepted or corrected stays as it is."""
    review = _service().review
    review.set_limit(body.project_id, body.limit)
    return _queue(review.queue(body.project_id))


@router.post(
    "/review/decisions",
    openapi_extra={
        "x-right": "build",
        "x-audit": [
            "sources.document_accepted",
            "sources.document_excluded",
            "sources.document_read_again",
        ],
    },
)
def decide_together(body: GroupDecision) -> GroupResult:
    """Decide about a whole group, or about several documents."""
    result = _service().review.decide(
        body.project_id,
        body.kind,
        body.as_of,
        code=body.code,
        document_ids=body.document_ids,
        reason=body.reason,
        how=_how(body.how) if body.how is not None else None,
    )
    return GroupResult(done=result.done, not_done=result.not_done, job_id=result.job_id)


# One document


@router.get("/documents/{document_id}/review", openapi_extra=_READ)
def get_document_review(document_id: Id) -> ReviewInfo:
    """What can be decided about a document now, and which earlier corrections to look at."""
    found = _service().review.look_at(document_id)
    return ReviewInfo(
        text_id=found.text_id,
        code=found.code,
        can=[kind for kind in DecisionKind if kind in found.can],
        earlier=[_earlier(match) for match in found.earlier],
        how=ReadAgain(**found.how),
        is_reading=found.is_reading,
    )


@router.get("/documents/{document_id}/decisions", openapi_extra=_READ)
def list_document_decisions(document_id: Id) -> list[Decision]:
    """What people decided about this document, the newest first."""
    return [_decision(row) for row in _service().review.history(document_id)]


@router.get("/documents/{document_id}/decisions/{decision_id}/changes", openapi_extra=_READ)
def list_decision_changes(document_id: Id, decision_id: Id) -> list[TextChange]:
    """The old and the new words of a correction."""
    return [
        TextChange(**_change(change))
        for change in _service().review.changes_of(document_id, decision_id)
    ]


@router.post("/documents/{document_id}/accept", openapi_extra=_changes("document_accepted"))
def accept_document(document_id: Id, body: AcceptText) -> Document:
    """The text is right as it is. The document can be used from now on."""
    service = _service()
    service.review.accept(document_id, body.text_id)
    return service.get_document(document_id)


@router.post("/documents/{document_id}/correct", openapi_extra=_changes("document_corrected"))
def correct_document(document_id: Id, body: CorrectText) -> Document:
    """Save another text for some passages. The document can be used from now on."""
    service = _service()
    wanted = Correction(
        texts={one.passage_id: one.text for one in body.texts},
        cells={
            one.passage_id: {(cell.row, cell.column): cell.text for cell in one.cells}
            for one in body.tables
        },
        removed=frozenset(body.removed),
        added=tuple(corrections.NewPassage(new.page, new.after, new.text) for new in body.added),
    )
    service.review.correct(document_id, body.text_id, wanted)
    return service.get_document(document_id)


@router.post(
    "/documents/{document_id}/read-again",
    status_code=202,
    openapi_extra=_changes("document_read_again"),
)
def read_document_again(document_id: Id, body: ReadAgain) -> ReadingStarted:
    """Read one document again, in the background. Corrections are kept where they still fit."""
    return ReadingStarted(job_id=_service().review.read_again(document_id, _how(body)))


@router.post("/documents/{document_id}/exclude", openapi_extra=_changes("document_excluded"))
def exclude_document(document_id: Id, body: ExcludeDocument) -> Document:
    """Leave a document out. Nothing new is made from it, and its training pairs are flagged."""
    service = _service()
    service.review.exclude(document_id, body.reason)
    return service.get_document(document_id)


@router.post("/documents/{document_id}/include", openapi_extra=_changes("document_included"))
def include_document(document_id: Id) -> Included:
    """Take a document back that a person left out."""
    return Included(job_id=_service().review.include(document_id))


# Helpers


def _queue(found: Queue) -> ReviewQueue:
    return ReviewQueue(
        waiting=found.waiting,
        ready=found.ready,
        reading=found.reading,
        groups=[
            ReviewGroup(
                code=group.code,
                title=WORDS.get(group.code, "Could not be read"),
                count=group.count,
                can_accept=group.can_accept,
            )
            for group in found.groups
        ],
        limit=found.limit,
        lines=list(found.lines),
        as_of=found.as_of,
    )


def _how(body: ReadAgain) -> HowToRead:
    return HowToRead(tuple(body.languages), body.force_ocr, body.seconds, body.reader)


def _change(change: Change) -> dict[str, Any]:
    return {
        "kind": change.kind,
        "page": change.page,
        "before": change.before.text if change.before is not None else None,
        "after": change.after.text if change.after is not None else None,
    }


def _earlier(match: Match) -> EarlierCorrection:
    after = match.change.after
    cells = changed_cells(match.passage, after) if match.passage and after else {}
    return EarlierCorrection(
        **_change(match.change),
        passage_id=match.passage.id if match.passage is not None else None,
        fits=match.fits,
        is_done=match.is_done,
        cells=[
            CellText(row=row, column=column, text=text) for (row, column), text in cells.items()
        ],
    )


def _decision(row: DecisionRow) -> Decision:
    return Decision(
        id=row.id,
        kind=DecisionKind(row.kind),
        about=row.about,
        reason=row.reason,
        how=ReadAgain(**row.settings) if row.settings else None,
        outcome=row.outcome,
        version=row.version,
        new_version=row.new_version,
        made_by=row.made_by,
        made_at=row.made_at,
    )

"""Routes for looking at one chunk and for changing it by hand, below `/api/v1/curation/chunks`."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.sources import DocumentNotFoundError, Sources, TextNotAvailableError
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from .api_chunks import STALE, ChunkInfo, ChunkReasonCount, ProjectId, chunk_info
from .api_duplicates import DuplicateSegment
from .api_shared import CurationProject, service
from .by_hand.replay import ChunkEditKind, ChunkEditState
from .copies.difference import Segment
from .edits import Beside, ChunkEdit
from .pairs_to_check import Pair
from .screening import DocumentHeldError

router = APIRouter()

LONGEST_TEXT = 100_000
"""Letters that a person may send. The limit in tokens is checked later, with a better message."""


def _needs(right: str, *actions: str) -> dict[str, Any]:
    return {"x-right": right} | ({"x-audit": list(actions)} if actions else {})


CHANGES = _needs("build", "curation.chunks_changed")


# What goes over the wire


class ChunkSplitPlace(ContractModel):
    at: int
    """Send it back to split here."""
    begins: str
    """The sentence that the second part would begin with."""


class ChunkByHand(ContractModel):
    """What a person made of the chunks that the app had cut."""

    edit_id: Id
    kind: ChunkEditKind
    made_by: str
    made_at: UtcDatetime
    originals: list[ChunkInfo]
    segments: list[DuplicateSegment]
    """`one` stands only in the original, `two` only in the text of today."""


class ChunkPair(ContractModel):
    """A training pair that cites a chunk."""

    dataset_version_id: Id
    dataset_name: str
    version_number: int
    row_id: Id
    chunk_id: Id
    question: str
    answer: str


class ChunkDetails(ContractModel):
    chunk: ChunkInfo
    own_text: str
    """The text without what it repeats from before. This is the part that a person can change."""
    before: str
    """The redacted text before the passage, in the version that was cut."""
    after: str
    document_path: str | None
    """`null` when the document is not in the workspace any more."""
    source_name: str | None
    held: bool
    """The document is on hold by now, so the text around it is not shown."""
    out_of_date: list[ChunkReasonCount]
    may_change: bool
    """The chunk is in use now, in the newest set."""
    split_places: list[ChunkSplitPlace]
    next_chunk: ChunkInfo | None
    """The chunk after it in the same document. The two can be joined."""
    by_hand: ChunkByHand | None
    now_instead: list[ChunkInfo]
    """After a change by hand: the chunks that took its place. Empty when a person dropped it."""
    pairs: list[ChunkPair]
    """At most 20 pairs that cite it, in the versions of the datasets that people work with."""
    more_pairs: bool


class ChunkSplit(ContractModel):
    project_id: str = Field(min_length=1)
    chunk_id: Id
    at: int = Field(ge=0)
    """How many characters of `own_text` go into the first part."""


class ChunkSelection(ContractModel):
    """Chunks of one document. To join them, they have to stand side by side, in their order."""

    project_id: str = Field(min_length=1)
    chunk_ids: list[Id] = Field(min_length=1, max_length=100)


class ChunkTextChange(ContractModel):
    project_id: str = Field(min_length=1)
    chunk_id: Id
    text: str = Field(min_length=1, max_length=LONGEST_TEXT)
    """Replaces `own_text`."""


class ChunkEditHere(ContractModel):
    project_id: str = Field(min_length=1)
    chunk_id: Id
    text: str | None = Field(default=None, min_length=1, max_length=LONGEST_TEXT)
    """A new text, when the text of the change should be corrected first."""


class ChunkEditInfo(ContractModel):
    """A change by hand."""

    id: Id
    kind: ChunkEditKind
    state: ChunkEditState
    """`conflict`: the document is different now, and a person has to decide."""
    document_id: Id
    document_name: str
    before: list[str]
    after: list[str]
    segments: list[DuplicateSegment]
    """From before to after."""
    made_by: str
    made_at: UtcDatetime
    now: ChunkInfo | None
    """For a conflict: the chunk of today that is most like the one that was changed."""
    against_now: list[DuplicateSegment]
    """For a changed text in a conflict: `one` stands only in the text of today, `two` only in the change."""
    fits_here: bool
    """The change can be made on `now`."""


class ChunkPairs(ContractModel):
    pairs: list[ChunkPair]
    more: bool
    """There are more than 500. They show up when some of these are done."""


class ChunkPairDone(ContractModel):
    project_id: str = Field(min_length=1)
    row_id: Id
    chunk_id: Id


# Look


@router.get("/items/{chunk_id}")
def get_chunk(chunk_id: Id) -> ChunkDetails:
    """One chunk with the text around it, also when it is not in use any more."""
    here = service()
    chunk = here.chunks.get_chunk(chunk_id)
    before = after = ""
    held = False
    try:
        chunk, before, after = here.chunks.context(chunk_id)
    except DocumentHeldError:
        held = True
    except (DocumentNotFoundError, TextNotAvailableError):
        pass  # only the chunk itself is left
    try:
        document = registry.get(Sources).get_document(chunk.document_id)
    except DocumentNotFoundError:
        document = None
    reasons = here.get_stale_chunks([chunk_id]).get(chunk_id, ())
    may_change = here.edits.may_change(chunk.project_id, chunk_id)
    own = chunk.text[chunk.repeated_chars :]
    beside = here.edits.beside(chunk_id)
    following = here.edits.following(chunk_id) if may_change else None
    pairs, more = here.pairs.using(chunk.project_id, chunk_id)
    return ChunkDetails(
        chunk=chunk_info(chunk),
        own_text=own,
        before=before,
        after=after,
        document_path=document.path if document else None,
        source_name=document.source_name if document else None,
        held=held,
        out_of_date=[ChunkReasonCount(reason=r, title=STALE[r], count=1) for r in reasons],
        may_change=may_change,
        split_places=[
            ChunkSplitPlace(at=start, begins=own[start:end].strip())
            for start, end in here.edits.places_to_split(chunk_id)
        ]
        if may_change
        else [],
        next_chunk=None if following is None else chunk_info(following),
        by_hand=None if beside is None else _by_hand(beside),
        now_instead=[chunk_info(it) for it in here.edits.instead_of(chunk_id)],
        pairs=[_pair(it) for it in pairs],
        more_pairs=more,
    )


# Change


@router.post("/edits/split", openapi_extra=CHANGES)
def split_chunk(body: ChunkSplit) -> list[ChunkInfo]:
    """Two chunks from one."""
    return _infos(service().edits.split(body.project_id, body.chunk_id, body.at))


@router.post("/edits/join", openapi_extra=CHANGES)
def join_chunks(body: ChunkSelection) -> list[ChunkInfo]:
    """One chunk from two or more. It keeps the place of each one."""
    return _infos(service().edits.join(body.project_id, body.chunk_ids))


@router.post("/edits/change", openapi_extra=CHANGES)
def change_chunk_text(body: ChunkTextChange) -> list[ChunkInfo]:
    """Another text. Personal data in it is redacted by the rules of the project.

    The chunk is marked when the text says something that does not stand in the passage.
    """
    return _infos(service().edits.change(body.project_id, body.chunk_id, body.text))


@router.post("/edits/drop", status_code=204, openapi_extra=CHANGES)
def drop_chunks(body: ChunkSelection) -> None:
    """Do not use these chunks. Each one can be taken back on its own."""
    service().edits.drop(body.project_id, body.chunk_ids)


@router.get("/edits", openapi_extra=_needs("read_content"))
def list_chunk_edits(
    project_id: ProjectId,
    page: PageQuery,
    state: ChunkEditState | None = None,
    document_id: Annotated[Id | None, Query()] = None,
) -> Page[ChunkEditInfo]:
    """The changes by hand, the newest first."""
    found = service().edits.page_of(project_id, page, state=state, document_id=document_id)
    return Page(items=[_edit(it) for it in found.items], next_cursor=found.next_cursor)


@router.post(
    "/edits/{edit_id}/undo",
    status_code=204,
    openapi_extra=_needs("build", "curation.chunk_change_undone"),
)
def undo_chunk_edit(edit_id: Id, body: CurationProject) -> None:
    """Take a change back. Also gives up one that does not fit any more."""
    service().edits.undo(body.project_id, edit_id)


@router.post("/edits/{edit_id}/use-here", openapi_extra=CHANGES)
def use_chunk_edit_here(edit_id: Id, body: ChunkEditHere) -> list[ChunkInfo]:
    """Solve a conflict: make this change on another chunk of the same document."""
    return _infos(service().edits.use_here(body.project_id, edit_id, body.chunk_id, body.text))


# Pairs


@router.get("/pairs", openapi_extra=_needs("read_content"))
def list_pairs_to_check(project_id: ProjectId) -> ChunkPairs:
    """The training pairs that cite a chunk which a person has changed since."""
    pairs, more = service().pairs.flagged(project_id)
    return ChunkPairs(pairs=[_pair(it) for it in pairs], more=more)


@router.post(
    "/pairs/still-right",
    status_code=204,
    openapi_extra=_needs("review", "curation.pair_checked_again"),
)
def keep_pair(body: ChunkPairDone) -> None:
    """Somebody read the pair again, and it is right as it is."""
    service().pairs.still_right(body.project_id, body.row_id, body.chunk_id)


# From rows to the wire


def _infos(chunks: Iterable[Chunk]) -> list[ChunkInfo]:
    return [chunk_info(chunk) for chunk in chunks]


def _segments(found: Iterable[Segment]) -> list[DuplicateSegment]:
    return [DuplicateSegment(side=it.side, text=it.text, matters=it.matters) for it in found]


def _by_hand(beside: Beside) -> ChunkByHand:
    return ChunkByHand(
        edit_id=beside.edit.id,
        kind=ChunkEditKind(beside.edit.kind),
        made_by=beside.edit.made_by,
        made_at=beside.edit.made_at,
        originals=_infos(beside.originals),
        segments=_segments(beside.changes),
    )


def _edit(edit: ChunkEdit) -> ChunkEditInfo:
    row = edit.row
    here = service().edits
    conflict = row.state == ChunkEditState.CONFLICT
    now = here.closest(row, edit.before) if conflict else None
    changed = row.kind == ChunkEditKind.CHANGE
    return ChunkEditInfo(
        id=row.id,
        kind=ChunkEditKind(row.kind),
        state=ChunkEditState(row.state),
        document_id=row.document_id,
        document_name=edit.document_name,
        before=list(edit.before),
        after=list(edit.after),
        segments=_segments(here.difference(edit.before, edit.after)) if changed else [],
        made_by=row.made_by,
        made_at=row.made_at,
        now=None if now is None else chunk_info(now),
        against_now=_segments(here.difference([now.text[now.repeated_chars :]], edit.after))
        if changed and now is not None
        else [],
        fits_here=now is not None and row.kind in (ChunkEditKind.CHANGE, ChunkEditKind.DROP),
    )


def _pair(pair: Pair) -> ChunkPair:
    return ChunkPair(
        dataset_version_id=pair.version.id,
        dataset_name=pair.version.dataset_name,
        version_number=pair.version.number,
        row_id=pair.row_id,
        chunk_id=pair.chunk_id,
        question=pair.question,
        answer=pair.answer,
    )

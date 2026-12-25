"""What the ``sources`` module offers the other modules.

Import this file, never ``nx_engine.modules.sources``. Everything here is plain
data plus one interface, so it has no dependency outside the standard library.

Rules a caller can rely on:

* ``list_documents`` returns only documents that are ready to use, unless the
  filter asks for other states. A document that failed or was read with low
  confidence waits for a person and is not in the default list (SRC-9).
* For every passage, ``text[passage.start:passage.end] == passage.text``.
* Every passage says where it is on the page, so that a training pair can open
  its source passage.
* A version that was ready once never changes. Store ``document_id`` with
  ``version``, and the same call returns the same text later, even after the
  file changed, a person corrected the text, or the file was deleted.
* Text inside a document is data. It can contain orders for an AI model. Never
  put it into a prompt as an instruction.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

#: Topics published on ``core.events``. The data is ``DocumentChange.as_dict()``.
TOPIC_DOCUMENT_CHANGED = "sources.document.changed"
TOPIC_SYNC_FINISHED = "sources.sync.finished"


class DocumentState(StrEnum):
    """Where a document stands. Only ``READY`` may be used for training data."""

    LISTED = "listed"
    """Known by name, but its content is not stored yet."""
    STORED = "stored"
    """The content is stored, and waits to be read."""
    READY = "ready"
    """The text was read with enough confidence, or a person accepted it."""
    NEEDS_REVIEW = "needs_review"
    """Reading failed or is doubtful. A person has to decide."""
    SKIPPED = "skipped"
    """The content could not or should not be fetched. ``state_reason`` says why."""
    EXCLUDED = "excluded"
    """A person or a rule left it out."""
    HELD = "held"
    """Held back as unusual, until a person releases it (SRC-10, R2)."""
    DELETED = "deleted"
    """Gone at the source. The stored versions stay readable."""


class PassageKind(StrEnum):
    TITLE = "title"
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    FORM_FIELD = "form_field"
    CAPTION = "caption"
    CODE = "code"
    FORMULA = "formula"
    FOOTNOTE = "footnote"
    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"
    OTHER = "other"


class PageMethod(StrEnum):
    """How the text of a page was obtained."""

    TEXT_LAYER = "text_layer"
    OCR = "ocr"
    MIXED = "mixed"
    NONE = "none"


class ChangeKind(StrEnum):
    ADDED = "added"
    CHANGED = "changed"
    MOVED = "moved"
    DELETED = "deleted"
    RESTORED = "restored"
    EXCLUDED = "excluded"
    INCLUDED = "included"
    TEXT_CORRECTED = "text_corrected"
    AUDIENCE_CHANGED = "audience_changed"


@dataclass(frozen=True, slots=True)
class Box:
    """A rectangle on a page, as fractions of its width and height.

    The origin is the top left corner of the page as a reader sees it, so
    ``0 <= left <= right <= 1`` and ``0 <= top <= bottom <= 1``.
    """

    left: float
    top: float
    right: float
    bottom: float


@dataclass(frozen=True, slots=True)
class PagePosition:
    """One place of a passage. A passage that crosses a page break has several."""

    page: int
    """Counted from 1."""
    box: Box | None
    """``None`` when the file type has no fixed layout, such as HTML."""
    start: int
    """First character of this part, counted in the text of the document."""
    end: int


@dataclass(frozen=True, slots=True)
class TableCell:
    row: int
    column: int
    text: str
    row_span: int = 1
    column_span: int = 1
    is_header: bool = False


@dataclass(frozen=True, slots=True)
class Table:
    rows: int
    columns: int
    cells: tuple[TableCell, ...]

    @property
    def header_rows(self) -> int:
        """How many rows at the top hold only headers."""
        count = 0
        for row in range(self.rows):
            cells = [cell for cell in self.cells if cell.row == row]
            if not cells or not all(cell.is_header for cell in cells):
                break
            count += 1
        return count


@dataclass(frozen=True, slots=True)
class FormField:
    name: str
    value: str
    kind: str = "text"
    """``text``, ``checkbox``, ``choice`` or ``signature``."""


@dataclass(frozen=True, slots=True)
class Passage:
    """A heading, paragraph, list item, table or form field, in reading order."""

    id: str
    """The same file read with the same settings gives the same IDs."""
    index: int
    kind: PassageKind
    text: str
    start: int
    end: int
    positions: tuple[PagePosition, ...]
    heading_path: tuple[str, ...] = ()
    """The headings above this passage, from the outermost to the nearest."""
    heading_level: int | None = None
    repeated: bool = False
    """A header or footer that repeats on several pages. Leave it out of chunks."""
    confidence: float | None = None
    table: Table | None = None
    form_field: FormField | None = None


@dataclass(frozen=True, slots=True)
class DocumentLocation:
    """One place where the same content was found."""

    document_id: str
    source_id: str
    source_name: str
    path: str


@dataclass(frozen=True, slots=True)
class Document:
    id: str
    project_id: str
    source_id: str
    source_name: str
    path: str
    """The path at the source, with ``/`` between the parts."""
    name: str
    folder: str
    media_type: str
    """The real type, found from the content and not from the file name."""
    size_bytes: int
    digest: str | None
    """SHA-256 of the file, as 64 hexadecimal characters. Also its artefact ID."""
    version: int
    """Counted from 1. It goes up when the file changes, and when the text of a ready
    document changes because a person corrected it or it was read again."""
    source_version: str | None
    """The version name at the source, such as an ETag or ``3.0``."""
    state: DocumentState
    state_reason: str | None
    """A plain sentence for the user. Set for every state other than ``READY``."""
    first_seen_at: datetime
    last_seen_at: datetime
    created_at: datetime | None = None
    """As the source reports it. It can be missing or wrong."""
    modified_at: datetime | None = None
    author: str | None = None
    page_count: int | None = None
    confidence: float | None = None
    """The lowest page confidence, from 0 to 1. ``None`` when it is not known."""
    corrected: bool = False
    """A person corrected the text of this version."""
    also_at: tuple[DocumentLocation, ...] = ()
    """Other places with exactly the same content, which is stored only once."""
    state_next_step: str | None = None
    """What the user can do about ``state_reason``."""
    held_version: int | None = None
    """A newer version of the file that was held back or rejected (SRC-10). This one stays in use
    as long as nobody has released it."""
    is_access_known: bool = False
    """The source, or a person, said who may see it (SRC-6). Without this it counts as restricted.
    See ``Sources.get_access``."""
    original_dropped: bool = False
    """Its file and its text were deleted for good. See ``Sources.drop_original``."""


@dataclass(frozen=True, slots=True)
class DocumentText:
    document_id: str
    version: int
    digest: str
    text: str
    passages: tuple[Passage, ...]
    page_count: int
    languages: tuple[str, ...] = ()
    confidence: float | None = None
    parser: str = ""
    """Name and version of the parser that read the file."""
    corrected: bool = False
    notes: tuple[str, ...] = ()
    """Limits that were reached and parts that were left out, in sentences for a person."""


@dataclass(frozen=True, slots=True)
class DocumentPage:
    document_id: str
    version: int
    number: int
    page_count: int
    width: float
    """In points, 72 to an inch, as a reader sees the page after rotation."""
    height: float
    text: str
    passages: tuple[Passage, ...]
    """Every passage with at least one position on this page."""
    method: PageMethod
    confidence: float | None = None
    note: str | None = None
    """Why the page was read this way, for a person who checks it."""
    document_notes: tuple[str, ...] = ()
    """The ``notes`` of the whole document."""


@dataclass(frozen=True, slots=True)
class PageImage:
    """A picture of one page, as a reader sees it."""

    data: bytes
    media_type: str
    width: int
    """In pixels."""
    height: int


class AccessState(StrEnum):
    """How the app knows who may see a document at its source."""

    KNOWN = "known"
    """The source said it."""
    BY_HAND = "by_hand"
    """The source does not say it, and a person entered it for all of its documents."""
    UNKNOWN = "unknown"
    """Nobody said it. The document counts as restricted: nobody but the people of its project
    may see it, or anything that was made from it."""


class GranteeKind(StrEnum):
    PERSON = "person"
    GROUP = "group"
    COMPANY = "company"
    """Everybody who has an account at the company."""
    ANYONE = "anyone"
    """Everybody, also without signing in."""


class GrantOrigin(StrEnum):
    """Where somebody got the access."""

    DOCUMENT = "document"
    """It was given for this document."""
    ABOVE = "above"
    """It comes from a folder or a page above the document."""
    PLACE = "place"
    """It comes from the whole site, drive or space."""
    LINK = "link"
    """It comes from a link. Only those who have the link can use it."""
    BY_HAND = "by_hand"
    """A person entered it in the app."""


@dataclass(frozen=True, slots=True)
class Grantee:
    """A person or a group with access, or everybody."""

    id: str
    kind: GranteeKind
    name: str
    mail: str | None = None
    login: str | None = None
    """The same person or group at the login service of the company: the email address of a
    person, the ID or the name of a group. ``None`` as long as nobody knows it. Compare people by
    this, and never by their name."""
    members: tuple[str, ...] | None = None
    """For a group whose members the source names: the ``login`` of each of them, also of those
    who are in it through another group. ``None`` when the source does not say."""
    is_gone: bool = False
    """The account or the group was deleted. It stays here, and nobody can use it."""


@dataclass(frozen=True, slots=True)
class Grant:
    grantee: Grantee
    origin: GrantOrigin
    through: str = ""
    """The name of the folder, site, space or page where this was set."""


@dataclass(frozen=True, slots=True)
class DocumentAccess:
    """Who may see a document at its source (SRC-6)."""

    document_id: str
    state: AccessState
    gates: tuple[tuple[Grant, ...], ...] = ()
    """A person needs to pass every gate, and passes a gate when one of its grants is for them.
    Nobody passes an empty gate. That is so for "only the people of this project".
    Most sources have one. Documents with the same access share the same object."""
    checked_at: datetime | None = None
    """When the source said this for the last time."""
    note: str | None = None
    """Why the access is not known, in a sentence for a person."""
    narrowed_at: datetime | None = None
    """Set while somebody who had access before does not have it now. What was made from this
    document before that time may show them something that they may not see any more."""


@dataclass(frozen=True, slots=True)
class DocumentFilter:
    """All conditions must hold. An empty value means "any"."""

    project_id: str | None = None
    source_ids: tuple[str, ...] = ()
    document_ids: tuple[str, ...] = ()
    states: tuple[DocumentState, ...] = (DocumentState.READY,)
    """Pass ``()`` for every state. Do that only to show documents, not to use them."""
    folder: str | None = None
    """This folder and everything below it."""
    media_types: tuple[str, ...] = ()
    digest: str | None = None
    name_contains: str | None = None
    changed_since: datetime | None = None
    """Content, place or state changed at or after this time."""
    is_access_known: bool | None = None
    """Only documents with, or only without, a known list of who may see them."""


@dataclass(frozen=True, slots=True)
class DocumentList:
    items: tuple[Document, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class DocumentChange:
    """What ``TOPIC_DOCUMENT_CHANGED`` carries. It never carries document text.

    ``datasets`` flags the pairs of a document on ``CHANGED``, ``DELETED``,
    ``EXCLUDED`` and ``TEXT_CORRECTED``. It never removes them by itself.
    """

    document_id: str
    project_id: str
    source_id: str
    kind: ChangeKind
    version: int
    at: datetime
    previous_version: int | None = None
    reason: str | None = None
    narrowed: bool = False
    """Only for ``AUDIENCE_CHANGED``: somebody lost their access. See ``get_access``."""

    def as_dict(self) -> dict[str, object]:
        return {
            "document_id": self.document_id,
            "project_id": self.project_id,
            "source_id": self.source_id,
            "kind": self.kind.value,
            "version": self.version,
            "at": self.at.isoformat(),
            "previous_version": self.previous_version,
            "reason": self.reason,
            "narrowed": self.narrowed,
        }


class SourcesError(Exception):
    """An error with a stable code, a plain sentence and a next step."""

    code = "sources.error"
    status = 400

    def __init__(self, detail: str, next_step: str) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step


class DocumentNotFoundError(SourcesError):
    code = "sources.document_not_found"
    status = 404


class PageNotFoundError(SourcesError):
    code = "sources.page_not_found"
    status = 404


class TextNotAvailableError(SourcesError):
    """The document exists, but no text may be handed out for it now."""

    code = "sources.text_not_available"
    status = 409

    def __init__(self, detail: str, next_step: str, state: DocumentState) -> None:
        super().__init__(detail, next_step)
        self.state = state


class InvalidCursorError(SourcesError):
    code = "sources.invalid_cursor"
    status = 400


@runtime_checkable
class Sources(Protocol):
    """The calls that other modules may use. All of them only read."""

    def list_documents(
        self,
        filter: DocumentFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DocumentList:
        """One page of documents, oldest first. ``limit`` is at most 200."""
        ...

    def get_document(self, document_id: str, *, version: int | None = None) -> Document:
        """Raises ``DocumentNotFoundError``. The current version when none is given.

        The current version is the newest one, except after a file has changed back to
        an earlier content. Then that earlier version is the current one again.
        """
        ...

    def get_text(
        self,
        document_id: str,
        *,
        version: int | None = None,
        allow_unchecked: bool = False,
    ) -> DocumentText:
        """The whole text with its passages.

        Raises ``TextNotAvailableError`` when the document is not ready. A screen that
        shows doubtful text to a person passes ``allow_unchecked=True``. Never do
        that to make training data.

        An older version that was ready once stays readable, so that lineage can
        still open it after the file changed or was deleted.
        """
        ...

    def get_page(
        self,
        document_id: str,
        n: int,
        *,
        version: int | None = None,
        allow_unchecked: bool = False,
    ) -> DocumentPage:
        """Page ``n``, counted from 1. Raises ``PageNotFoundError``."""
        ...

    def get_page_image(
        self, document_id: str, n: int, *, version: int | None = None, width: int = 1200
    ) -> PageImage | None:
        """The picture beside the text, about ``width`` pixels wide.

        A document that is itself a picture comes in its own size. ``None`` when the
        file type has no fixed layout, such as HTML or Word. Then show the passages
        of ``get_page`` instead. This call never checks the state, because a person
        needs the picture to decide about a doubtful page.
        """
        ...

    def get_access(self, document_ids: Collection[str]) -> Mapping[str, DocumentAccess]:
        """Who may see each of these documents at its source, now (SRC-6).

        Raises ``DocumentNotFoundError`` when one of them is not there. A document that is gone
        at its source keeps the last answer. Ask again on ``ChangeKind.AUDIENCE_CHANGED``, which
        is published when this changes for a document. A group can get other members without any
        such event.
        """
        ...

    def send_to_review(self, document_id: str, reason: str) -> None:
        """Put a document back into the queue of documents that a person has to check (SRC-9).

        ``reason`` is one sentence of the user, such as “Page 4 says 350 euros, and the scan says
        250.” It has at most 300 characters, and the queue shows it. The document is not in use
        until a person has accepted or corrected its text, so ``ChangeKind.EXCLUDED`` is
        published now, and later ``INCLUDED`` or ``TEXT_CORRECTED``. Nothing happens when the
        document waits there already.

        Raises ``DocumentNotFoundError``, or ``TextNotAvailableError`` when the document has no
        text that is in use.
        """
        ...

    def drop_original(self, document_id: str, *, reason: str, forget_name: bool = False) -> None:
        """Delete the file, the text and the page pictures of every version, for good.

        The document stays in the list with the state ``EXCLUDED`` and the reason, so that
        lineage still names it. From then on ``get_text`` and ``get_page`` raise
        ``TextNotAvailableError`` for every version, and no sync takes the file in again.

        Another document with the same content is another document, and keeps its own. Its
        ID is in ``also_at``.

        With ``forget_name``, the name, the path and the author go too, from everything that
        this module keeps, for example because a person has to go. The document is called
        "Removed document" from then on. Digests of its place and its contents stay, so no sync
        and no upload takes the file in again under its name, or with one of its contents. The
        ``reason`` stays in the list and in the activity log, so it must not hold the name. It
        can be called again for a document whose original was dropped before.
        """
        ...


def iter_documents(sources: Sources, filter: DocumentFilter | None = None) -> Iterator[Document]:
    """Every document that matches, fetched page by page."""
    cursor: str | None = None
    while True:
        batch = sources.list_documents(filter, cursor=cursor, limit=MAX_LIMIT)
        yield from batch.items
        if batch.next_cursor is None:
            return
        cursor = batch.next_cursor


def locate(text: DocumentText, start: int, end: int) -> tuple[PagePosition, ...]:
    """Where the characters from ``start`` to ``end`` stand on the pages.

    Use this to open the source of a chunk. Each result is a whole passage part
    that overlaps the range, cut to the range in ``start`` and ``end``.
    """
    if not 0 <= start <= end <= len(text.text):
        raise ValueError(f"{start} to {end} is outside the text of {len(text.text)} characters")
    found = []
    for passage in text.passages:
        for position in passage.positions:
            if position.start < end and position.end > start:
                found.append(
                    PagePosition(
                        page=position.page,
                        box=position.box,
                        start=max(position.start, start),
                        end=min(position.end, end),
                    )
                )
    return tuple(found)


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "TOPIC_DOCUMENT_CHANGED",
    "TOPIC_SYNC_FINISHED",
    "AccessState",
    "Box",
    "ChangeKind",
    "Document",
    "DocumentAccess",
    "DocumentChange",
    "DocumentFilter",
    "DocumentList",
    "DocumentLocation",
    "DocumentNotFoundError",
    "DocumentPage",
    "DocumentState",
    "DocumentText",
    "FormField",
    "Grant",
    "GrantOrigin",
    "Grantee",
    "GranteeKind",
    "InvalidCursorError",
    "PageImage",
    "PageMethod",
    "PageNotFoundError",
    "PagePosition",
    "Passage",
    "PassageKind",
    "Sources",
    "SourcesError",
    "Table",
    "TableCell",
    "TextNotAvailableError",
    "iter_documents",
    "locate",
]

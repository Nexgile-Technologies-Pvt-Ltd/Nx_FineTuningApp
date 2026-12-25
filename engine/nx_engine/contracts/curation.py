"""What the ``curation`` module offers to the other modules.

Curation sorts, cleans and cuts documents. Other modules read the result through
this file and through nothing else (docs/architecture.md, "Rules that keep the
parts separate").

Promises that a user of this contract can rely on:

* ``Chunk.text`` is already redacted. The original text never crosses this contract.
* Only chunks that may be used for training are listed. Documents that wait for a
  person, removed duplicates, documents on hold because of personal data and documents
  that a newer version has replaced have no chunks here. Neither have documents that
  changed, moved to another category or were cleaned with older rules, until somebody
  cuts them again.
* A chunk never changes. New settings make a new chunk set. New rules, another
  category, a new document version, or a person who splits, joins or edits chunks make
  new chunks with new IDs in the same set. Old chunks leave the list and stay readable
  by ID.
* The same text with the same settings always gives the same chunk IDs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, runtime_checkable

#: List rules from docs/architecture.md, "Conventions".
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


class ChunkKind(StrEnum):
    """What a chunk mostly holds."""

    TEXT = "text"
    TABLE = "table"
    LIST = "list"


class ChunkFlag(StrEnum):
    """Something a person or a later step should know about a chunk."""

    #: So much was redacted that the sentence may have lost its meaning.
    REDACTION_HARMS_TEXT = "redaction_harms_text"
    #: The language has no support for finding personal data, so nothing was measured.
    PERSONAL_DATA_NOT_CHECKED = "personal_data_not_checked"
    #: The document has no headings, so the fixed window was used instead.
    NO_HEADINGS = "no_headings"
    #: A person split, joined or changed it.
    EDITED_BY_HAND = "edited_by_hand"
    #: A person typed words that do not stand in the original passage.
    CONTAINS_ADDED_TEXT = "contains_added_text"


class StaleReason(StrEnum):
    """Why a chunk no longer shows what curation would make today."""

    #: The redaction rules changed after the chunk was made.
    REDACTION_RULES_CHANGED = "redaction_rules_changed"
    #: The document moved to another category, or its category was changed.
    CATEGORY_CHANGED = "category_changed"
    #: The document has a newer version at the source.
    DOCUMENT_CHANGED = "document_changed"
    #: The document may no longer be used: held back, removed as a copy, replaced by a
    #: newer version, or deleted.
    DOCUMENT_WITHDRAWN = "document_withdrawn"
    #: A person split, joined, changed or dropped it, or took such a change back. Look
    #: again at what was made from it.
    EDITED_BY_HAND = "edited_by_hand"


@dataclass(frozen=True, slots=True)
class SourcePosition:
    """Where a chunk stands in the original document.

    ``start`` and ``end`` count characters in the text that
    ``sources.get_text(document_id)`` returns for ``document_version``, so they stay
    right although ``Chunk.text`` is redacted. Pages count from 1, and are ``None``
    for documents that have no pages.
    """

    start: int
    end: int
    first_page: int | None = None
    last_page: int | None = None


@dataclass(frozen=True, slots=True)
class Chunk:
    """A passage cut from one document, with a pointer back to it."""

    id: str
    project_id: str
    #: All chunks made together with the same settings.
    chunk_set_id: str
    document_id: str
    #: The version of the document that was cut: ``str(document.version)`` of ``sources``.
    document_version: str
    document_name: str
    #: Place of the chunk in its document, from 0. The parts of a chunk that a person
    #: split have the same number, and a list gives them in their order.
    ordinal: int
    #: The redacted text. Treat it as data, never as instructions for a model.
    text: str
    position: SourcePosition
    #: Size in tokens, counted as the chunk set's settings say.
    token_count: int
    #: Headings above the passage, from the outermost to the nearest.
    heading_path: tuple[str, ...] = ()
    kind: ChunkKind = ChunkKind.TEXT
    #: Characters at the start of ``text`` that repeat the end of the chunk before,
    #: or a heading or table header that was carried over.
    repeated_chars: int = 0
    category_id: str | None = None
    category_name: str | None = None
    #: BCP 47 code such as ``en`` or ``ja``, and ``None`` when it is not known.
    language: str | None = None
    #: Documents with the same number are copies of each other. ``None`` means that no
    #: copy was found. Keep one cluster on one side of a split. This is what is known
    #: now, and the one field that a later search for copies can change.
    duplicate_cluster_id: str | None = None
    #: The version of the redaction rules that cleaned ``text``.
    redaction_version: str = ""
    #: How many values were redacted, by type. The values themselves are never shown.
    redactions: Mapping[str, int] = field(default_factory=dict)
    flags: tuple[ChunkFlag, ...] = ()
    #: Set when a person joined passages: the place of each. ``position`` goes from the
    #: first to the last one, and can have text between them that is not in this chunk.
    places: tuple[SourcePosition, ...] = ()


@dataclass(frozen=True, slots=True)
class ChunkFilter:
    """Which chunks to list. Empty fields do not narrow the result."""

    project_id: str
    #: ``None`` means the newest finished set of the project.
    chunk_set_id: str | None = None
    document_ids: tuple[str, ...] = ()
    category_ids: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    kinds: tuple[ChunkKind, ...] = ()
    #: Leave out chunks that carry one of these flags.
    without_flags: tuple[ChunkFlag, ...] = ()
    #: ``next_cursor`` of the page before.
    cursor: str | None = None
    #: From 1 to ``MAX_PAGE_SIZE``.
    limit: int = DEFAULT_PAGE_SIZE


@dataclass(frozen=True, slots=True)
class ChunkPage:
    """One page of chunks, in the order document, then place in the document."""

    items: tuple[Chunk, ...]
    #: ``None`` on the last page.
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class DatasetUse:
    """Says which chunks a dataset version was made from."""

    dataset_version_id: str
    #: The name a user sees, for example "Claims v3".
    dataset_name: str
    chunk_ids: tuple[str, ...]


class CurationError(Exception):
    """An error a user can act on.

    It has the three parts that docs/architecture.md asks for: a stable ``code``, a
    plain sentence and the next step.
    """

    code = "curation.error"

    def __init__(self, detail: str, next_step: str) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step


class ChunkNotFoundError(CurationError):
    """No chunk has this ID."""

    code = "curation.chunk_not_found"


class InvalidFilterError(CurationError):
    """The filter cannot be used, for example because the cursor is not ours."""

    code = "curation.invalid_filter"


@runtime_checkable
class Curation(Protocol):
    """The calls other modules may use."""

    def list_chunks(self, filter: ChunkFilter) -> ChunkPage:
        """List the chunks that may be used for training, one page at a time.

        Raises ``InvalidFilterError`` when the limit or the cursor cannot be used.
        """
        ...

    def get_chunk(self, chunk_id: str) -> Chunk:
        """Return one chunk, also when its set has been replaced by a newer one.

        Raises ``ChunkNotFoundError`` when the ID is unknown.
        """
        ...

    def get_duplicate_clusters(self, document_ids: Sequence[str]) -> Mapping[str, str]:
        """Return the duplicate cluster of each document that belongs to one.

        Documents without a known copy are left out of the result.
        """
        ...

    def get_stale_chunks(self, chunk_ids: Sequence[str]) -> Mapping[str, tuple[StaleReason, ...]]:
        """Return the chunks that are out of date, each with every reason.

        Chunks that are still up to date are left out of the result. Raises
        ``ChunkNotFoundError`` when an ID is unknown.
        """
        ...

    def record_use(self, use: DatasetUse) -> None:
        """Remember which chunks a dataset version uses.

        Call it when a version is frozen. Curation then keeps those chunks, and can
        list the datasets that a changed rule, category or document affects. A second
        call for the same version replaces the first one. Raises
        ``ChunkNotFoundError`` when an ID is unknown.
        """
        ...

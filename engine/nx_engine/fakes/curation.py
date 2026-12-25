"""A working stand-in for the ``curation`` module.

ALL DATA IN THIS FILE IS MADE UP. The company, the people and the policies do not
exist. Every document name starts with "SAMPLE" so that nobody mistakes the data for
real output on a screen.

Use ``FakeCuration()`` for the built-in sample, or ``FakeCuration(chunks)`` with
your own chunks, for example from ``make_chunk``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from nx_engine.contracts.curation import (
    MAX_PAGE_SIZE,
    Chunk,
    ChunkFilter,
    ChunkFlag,
    ChunkKind,
    ChunkNotFoundError,
    ChunkPage,
    DatasetUse,
    InvalidFilterError,
    SourcePosition,
    StaleReason,
)

#: The project and the chunk sets of the built-in sample.
SAMPLE_PROJECT_ID = "sample-project"
SAMPLE_CHUNK_SET_ID = "sample-chunk-set-2"
SAMPLE_OLD_CHUNK_SET_ID = "sample-chunk-set-1"

_SEPARATOR = "\n\n"


@dataclass(frozen=True, slots=True)
class _Passage:
    """A passage before and after redaction. ``redacted`` is empty when equal."""

    original: str
    headings: tuple[str, ...]
    redacted: str = ""
    redactions: Mapping[str, int] = field(default_factory=dict)
    page: int = 1
    kind: ChunkKind = ChunkKind.TEXT
    flags: tuple[ChunkFlag, ...] = ()


@dataclass(frozen=True, slots=True)
class _Document:
    id: str
    name: str
    category: tuple[str, str]
    passages: tuple[_Passage, ...]
    language: str = "en"
    cluster: str | None = None


_CLAIMS = ("sample-cat-claims", "Claims")
_TRAVEL = ("sample-cat-travel", "Travel")
_IT = ("sample-cat-it", "IT security")

_CLAIM_LIMIT = _Passage(
    "A branch may approve a water damage claim of up to 5,000 euros. "
    "A larger claim goes to the regional office.",
    ("Water damage", "Approval limits"),
)

_DOCUMENTS = (
    _Document(
        "sample-doc-claims-guide",
        "SAMPLE claims guide.pdf",
        _CLAIMS,
        (
            _CLAIM_LIMIT,
            _Passage(
                "Send questions to Mara Example at mara@example.com within 14 days.",
                ("Water damage", "Contact"),
                redacted="Send questions to [PERSON] at [EMAIL] within 14 days.",
                redactions={"person": 1, "email": 1},
                page=2,
            ),
            _Passage(
                "| Damage | Days to decide |\n| --- | --- |\n| Water | 10 |\n| Fire | 20 |",
                ("Deadlines",),
                page=2,
                kind=ChunkKind.TABLE,
            ),
        ),
        cluster="sample-cluster-1",
    ),
    _Document(
        "sample-doc-claims-guide-copy",
        "SAMPLE claims guide (copy for branches).docx",
        _CLAIMS,
        (_CLAIM_LIMIT,),
        cluster="sample-cluster-1",
    ),
    _Document(
        "sample-doc-travel",
        "SAMPLE travel rules.docx",
        _TRAVEL,
        (
            _Passage(
                "Book trains in second class. First class needs approval by a manager.",
                ("Trains",),
            ),
            _Passage(
                "- Keep every receipt.\n- Hand in receipts within 30 days.\n- Use the travel form.",
                ("Receipts",),
                kind=ChunkKind.LIST,
            ),
        ),
    ),
    _Document(
        "sample-doc-travel-ja",
        "SAMPLE 出張規程.pdf",
        _TRAVEL,
        (
            _Passage(
                "出張は事前に承認を受けてください。領収書は三十日以内に提出します。",
                (),
                flags=(ChunkFlag.NO_HEADINGS, ChunkFlag.PERSONAL_DATA_NOT_CHECKED),
            ),
        ),
        language="ja",
    ),
    _Document(
        "sample-doc-it",
        "SAMPLE laptop policy.html",
        _IT,
        (
            _Passage(
                "Report a lost laptop on the same day. The help desk locks the device.",
                ("Lost devices",),
            ),
            _Passage(
                "Call Jo Sample, +49 30 5550100, or Kim Sample, +49 30 5550101.",
                ("Lost devices", "On call"),
                redacted="Call [PERSON], [PHONE], or [PERSON], [PHONE].",
                redactions={"person": 2, "phone": 2},
                flags=(ChunkFlag.REDACTION_HARMS_TEXT,),
            ),
        ),
    ),
)


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def make_chunk(text: str, **changes: object) -> Chunk:
    """Build one made-up chunk for a test. Pass any ``Chunk`` field to change it."""
    values: dict[str, object] = {
        "id": f"fake-chunk-{_digest(text, repr(sorted(changes.items(), key=str)))[:16]}",
        "project_id": SAMPLE_PROJECT_ID,
        "chunk_set_id": SAMPLE_CHUNK_SET_ID,
        "document_id": "fake-document",
        "document_version": _digest(text),
        "document_name": "SAMPLE test document.txt",
        "ordinal": 0,
        "text": text,
        "position": SourcePosition(0, len(text)),
        "token_count": max(1, len(text) // 4),
        "language": "en",
        "redaction_version": "fake-rules-1",
    }
    values.update(changes)
    return Chunk(**values)  # type: ignore[arg-type]


def sample_chunks() -> tuple[Chunk, ...]:
    """The built-in sample: a current set, and an older one that is still readable."""
    chunks = []
    for chunk_set_id in (SAMPLE_OLD_CHUNK_SET_ID, SAMPLE_CHUNK_SET_ID):
        for document in _DOCUMENTS:
            source_text = _SEPARATOR.join(p.original for p in document.passages)
            start = 0
            for ordinal, passage in enumerate(document.passages):
                text = passage.redacted or passage.original
                end = start + len(passage.original)
                chunks.append(
                    make_chunk(
                        text,
                        id=f"{chunk_set_id}-{document.id}-{ordinal}",
                        chunk_set_id=chunk_set_id,
                        document_id=document.id,
                        document_version=_digest(source_text),
                        document_name=document.name,
                        ordinal=ordinal,
                        position=SourcePosition(start, end, passage.page, passage.page),
                        heading_path=passage.headings,
                        kind=passage.kind,
                        category_id=document.category[0],
                        category_name=document.category[1],
                        language=document.language,
                        duplicate_cluster_id=document.cluster,
                        redactions=dict(passage.redactions),
                        flags=passage.flags,
                    )
                )
                start = end + len(_SEPARATOR)
    return tuple(chunks)


class FakeCuration:
    """Serves chunks from memory, with the same filters and paging as the module."""

    #: The registry and the screens can use this to show the "sample data" banner.
    is_fake = True

    def __init__(self, chunks: Iterable[Chunk] | None = None) -> None:
        self._chunks = tuple(sample_chunks() if chunks is None else chunks)
        self._by_id = {chunk.id: chunk for chunk in self._chunks}
        #: What the code under test recorded, by dataset version.
        self.uses: dict[str, DatasetUse] = {}
        self._stale: dict[str, tuple[StaleReason, ...]] = {}

    def list_chunks(self, filter: ChunkFilter) -> ChunkPage:
        if not 1 <= filter.limit <= MAX_PAGE_SIZE:
            raise InvalidFilterError(
                f"The page size is {filter.limit}, but it must be from 1 to {MAX_PAGE_SIZE}.",
                f"Ask for at most {MAX_PAGE_SIZE} chunks and follow next_cursor.",
            )
        matches = self._matches(filter)
        start = _read_cursor(filter.cursor)
        end = start + filter.limit
        more = end < len(matches)
        return ChunkPage(tuple(matches[start:end]), _write_cursor(end) if more else None)

    def get_chunk(self, chunk_id: str) -> Chunk:
        try:
            return self._by_id[chunk_id]
        except KeyError:
            raise ChunkNotFoundError(
                f"There is no chunk with the ID {chunk_id}.",
                "List the chunks of the project and use one of their IDs.",
            ) from None

    def get_duplicate_clusters(self, document_ids: Sequence[str]) -> Mapping[str, str]:
        wanted = set(document_ids)
        return {
            chunk.document_id: chunk.duplicate_cluster_id
            for chunk in self._chunks
            if chunk.document_id in wanted and chunk.duplicate_cluster_id is not None
        }

    def get_stale_chunks(self, chunk_ids: Sequence[str]) -> Mapping[str, tuple[StaleReason, ...]]:
        for chunk_id in chunk_ids:
            self.get_chunk(chunk_id)
        return {i: self._stale[i] for i in chunk_ids if i in self._stale}

    def record_use(self, use: DatasetUse) -> None:
        for chunk_id in use.chunk_ids:
            self.get_chunk(chunk_id)
        self.uses[use.dataset_version_id] = use

    def make_stale(self, chunk_id: str, *reasons: StaleReason) -> None:
        """For tests: let ``get_stale_chunks`` report this chunk. Not in the contract."""
        self._stale[self.get_chunk(chunk_id).id] = reasons

    def _matches(self, filter: ChunkFilter) -> list[Chunk]:
        in_project = [c for c in self._chunks if c.project_id == filter.project_id]
        chunk_set_id = filter.chunk_set_id
        if chunk_set_id is None and in_project:
            chunk_set_id = in_project[-1].chunk_set_id
        found = [
            chunk
            for chunk in in_project
            if chunk.chunk_set_id == chunk_set_id
            and (not filter.document_ids or chunk.document_id in filter.document_ids)
            and (not filter.category_ids or chunk.category_id in filter.category_ids)
            and (not filter.languages or chunk.language in filter.languages)
            and (not filter.kinds or chunk.kind in filter.kinds)
            and not set(filter.without_flags) & set(chunk.flags)
        ]
        return sorted(found, key=lambda chunk: (chunk.document_id, chunk.ordinal))


def _write_cursor(position: int) -> str:
    return base64.urlsafe_b64encode(f"fake:{position}".encode()).decode()


def _read_cursor(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        prefix, _, position = base64.urlsafe_b64decode(cursor.encode()).decode().partition(":")
        if prefix != "fake" or int(position) < 0:
            raise ValueError(cursor)
        return int(position)
    except (binascii.Error, ValueError):
        raise InvalidFilterError(
            "The cursor is not one that this list returned.",
            "Start again without a cursor.",
        ) from None

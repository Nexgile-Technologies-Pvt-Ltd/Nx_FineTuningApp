"""What a changed document means for the next training (MON-4, MON-8).

A row holds as long as every passage that it was made from still says the same. So a change in one
document takes out only the rows of the passages that changed, and only the new passages need new
rows. All other rows are earlier rows: a refresh trains a sample of them again, so that the model
does not forget.

Everything is read row by row. Only the digests stay in memory.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import batched
from typing import Protocol

from nx_engine.contracts.curation import MAX_PAGE_SIZE, Chunk, ChunkFilter, Curation, CurationError
from nx_engine.contracts.datasets import (
    DatasetRow,
    Datasets,
    DatasetVersion,
    NewRow,
    Split,
    VersionState,
)
from nx_engine.contracts.datasets import VersionNotFoundError as DatasetGoneError
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.monitoring import ChangedDocument, DocumentEffect
from nx_engine.contracts.registry import Direction, NodeKind, Registry, Version
from nx_engine.contracts.sources import (
    MAX_LIMIT,
    Document,
    DocumentFilter,
    DocumentState,
    Sources,
    SourcesError,
)

_AT_ONCE = 200
_OUT = (DocumentState.EXCLUDED, DocumentState.HELD, DocumentState.SKIPPED)
_MOST_PARENTS = 100


@dataclass(frozen=True, slots=True, kw_only=True)
class DataParts:
    registry: Registry
    datasets: Datasets
    curation: Curation
    sources: Sources
    evaluation: Evaluation


class _Cited(Protocol):
    """A passage that a row was made from."""

    @property
    def document_id(self) -> str: ...
    @property
    def document_version(self) -> str: ...
    @property
    def chunk_digest(self) -> str: ...


@dataclass(slots=True, kw_only=True)
class _Known:
    """One document that rows cite, as it is now."""

    document: Document | None
    passages: frozenset[str] | None = None
    """The digests of its passages now. None while the new version was not cut."""
    was_looked_up: bool = False


type _Group = tuple[str, str, str]
"""The kind, the category and the split of a row."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Choice:
    """The rows for a refresh, and why it is these."""

    version: Version
    seed: str
    without: frozenset[str]
    without_rows: frozenset[bytes]
    documents: tuple[ChangedDocument, ...]
    documents_total: int
    rows_total: int
    rows_of_changed: int
    rows_out: int
    """Earlier rows that do not hold any more. Those that a refresh has corrected already do
    not count here, and not in the total."""
    rows_new: int
    uncut: tuple[str, ...]
    """Changed documents whose new version has no passages yet."""
    passages: tuple[Chunk, ...]
    """New passages without a row."""
    numbers: Mapping[_Group, Sequence[int]]
    """One number for each earlier row that holds. The lowest ones are in the sample."""

    @property
    def is_something_new(self) -> bool:
        """There is something that the live version has not learnt, or could learn."""
        return bool(self.rows_new or self.passages or self.uncut)

    def kept(self, percent: int) -> int:
        return sum(_size(len(numbers), percent) for numbers in self.numbers.values())

    def limits(self, percent: int) -> dict[_Group, int]:
        """A row whose number is at most this is in the sample."""
        return {
            group: sorted(numbers)[size - 1]
            for group, numbers in self.numbers.items()
            if (size := _size(len(numbers), percent))
        }


@dataclass(slots=True)
class _Seen:
    """One row on its way past."""

    row: DatasetRow
    is_new: bool
    holds: bool
    was_removed: bool
    """Somebody took it out of its dataset after the training."""


@dataclass(slots=True)
class _Count:
    removed: int = 0
    out: Counter[frozenset[str]] = field(default_factory=Counter)
    """Rows that do not hold, by the documents that they cite."""
    of_changed: int = 0
    new: int = 0
    of_document: Counter[str] = field(default_factory=Counter)
    cited: set[str] = field(default_factory=set)
    """The digests of the passages that have a row which holds."""
    newest: dict[str, str] = field(default_factory=dict)
    """The newest version of each document that the live version has learnt from."""
    numbers: dict[_Group, list[int]] = field(default_factory=dict)


class RefreshData:
    def __init__(self, parts: DataParts) -> None:
        self._parts = parts

    def documents_behind(self, version: Version) -> Mapping[str, str]:
        """Each changed document behind a version, with its mark. Quick enough to ask often: the
        registry knows the documents of a frozen dataset, so no row is read."""
        cited: dict[str, str] = {}
        cursor = None
        while True:
            page = self._parts.registry.trace(
                version.id,
                Direction.BACKWARD,
                kind=NodeKind.VERSION,
                only=(NodeKind.DOCUMENT,),
                cursor=cursor,
                limit=_AT_ONCE,
            )
            for node in page.nodes:
                cited[node.id] = _newer(node.object_version or "", cited.get(node.id, ""))
            cursor = page.next_cursor
            if cursor is None:
                break
        found = {}
        for ids in batched(cited, _AT_ONCE):
            for id, document in documents_now(self._parts.sources, ids).items():
                effect = effect_on(document, cited[id])
                if effect is not None:
                    found[id] = _mark(document)
        return found

    def choose(
        self,
        version: Version,
        *,
        seed: str,
        without: Collection[str] = (),
        without_rows: Collection[str] = (),
    ) -> Choice:
        """Reads every row once, and changes nothing. ``without_rows`` are digests of rows."""
        digests = frozenset(bytes.fromhex(it) for it in without_rows)
        look = _Look(self._parts, version, without, digests)
        count = _Count()
        for seen in look.rows():
            self._count(seen, look, count, seed)
        documents = self._changed(look, count)
        changed = [it.id for it in documents if it.effect is DocumentEffect.CHANGED]
        news = {it.id for it in documents}
        out = count.removed + sum(rows for ids, rows in count.out.items() if ids & news)
        return Choice(
            version=version,
            seed=seed,
            without=look.without,
            without_rows=digests,
            documents=documents,
            documents_total=len(count.newest),
            rows_total=out + sum(len(numbers) for numbers in count.numbers.values()),
            rows_of_changed=count.of_changed,
            rows_out=out,
            rows_new=count.new,
            uncut=tuple(id for id in changed if look.known[id].passages is None),
            passages=look.without_rows(changed, count),
            numbers=count.numbers,
        )

    def rows(self, choice: Choice, percent: int) -> Iterator[tuple[str, NewRow]]:
        """All new rows, and this share of the earlier ones, each with its digest. A row that is
        in the test data by now is left out, and so is the hidden part of a test set."""
        limits = choice.limits(percent)
        hidden = self._parts.evaluation.hidden_dataset_rows()
        look = _Look(self._parts, choice.version, choice.without, choice.without_rows)
        chosen = (
            (seen.row.content_digest, copy_of(seen.row))
            for seen in look.rows()
            if seen.holds
            and seen.row.row_id not in hidden
            and (seen.is_new or _number(choice.seed, seen.row) <= limits.get(_group(seen.row), -1))
        )
        line_id = choice.version.line_id
        for some in batched(chosen, _AT_ONCE):
            rows = [row for _, row in some]
            in_test = self._parts.datasets.find_test_overlaps(line_id, rows)
            yield from (it for place, it in enumerate(some) if place not in in_test)

    def _count(self, seen: _Seen, look: _Look, count: _Count, seed: str) -> None:
        row = seen.row
        if seen.holds:
            count.cited.update(it.chunk_digest for it in row.citations)
        if seen.is_new:
            if seen.holds:
                count.new += 1
            return
        ids = {it.document_id for it in row.citations}
        count.of_document.update(ids)
        count.of_changed += any(
            effect_on(look.known[it.document_id].document, it.document_version) is not None
            for it in row.citations
        )
        for it in row.citations:
            newest = count.newest.get(it.document_id, "")
            count.newest[it.document_id] = _newer(it.document_version, newest)
        if seen.holds:
            count.numbers.setdefault(_group(row), []).append(_number(seed, row))
        elif seen.was_removed:
            count.removed += 1
        else:
            count.out[frozenset(ids)] += 1

    @staticmethod
    def _changed(look: _Look, count: _Count) -> tuple[ChangedDocument, ...]:
        found = []
        for id, version in count.newest.items():
            document = look.known[id].document
            effect = effect_on(document, version)
            if id in look.without:
                effect = DocumentEffect.GONE
            if effect is None:
                continue
            found.append(
                ChangedDocument(
                    id=id,
                    name=look.names[id],
                    effect=effect,
                    detail=detail_of(document, effect, version),
                    rows=count.of_document[id],
                )
            )
        found.sort(key=lambda it: (it.name.casefold(), it.id))
        return tuple(found)


class _Now:
    """The cited documents as they are now. Each one is looked up once."""

    def __init__(self, parts: DataParts, project_id: str, without: Collection[str]) -> None:
        self._parts = parts
        self._project_id = project_id
        self.without = frozenset(without)
        self.known: dict[str, _Known] = {}

    def holds(self, cited: Iterable[_Cited]) -> bool:
        """Every passage still says the same. Call ``get_to_know`` before."""
        for it in cited:
            if it.document_id in self.without:
                return False
            known = self.known[it.document_id]
            effect = effect_on(known.document, it.document_version)
            if effect is None:
                continue
            if effect is not DocumentEffect.CHANGED or known.passages is None:
                return False
            if it.chunk_digest not in known.passages:
                return False
        return True

    def get_to_know(self, cited: Sequence[_Cited]) -> None:
        ids = dict.fromkeys(it.document_id for it in cited)
        for some in batched((id for id in ids if id not in self.known), _AT_ONCE):
            for id, document in documents_now(self._parts.sources, some).items():
                self.known[id] = _Known(document=document)
        for it in cited:
            known = self.known[it.document_id]
            if known.document is None or known.was_looked_up:
                continue
            if effect_on(known.document, it.document_version) is DocumentEffect.CHANGED:
                found = self.cut(known.document)
                known.passages = frozenset(digest_of(chunk.text) for chunk in found) or None
                known.was_looked_up = True

    def cut(self, document: Document) -> list[Chunk]:
        """The passages of the newest version. Empty when only an older one was cut."""
        found: list[Chunk] = []
        cursor = None
        while True:
            try:
                page = self._parts.curation.list_chunks(
                    ChunkFilter(
                        project_id=self._project_id,
                        document_ids=(document.id,),
                        cursor=cursor,
                        limit=MAX_PAGE_SIZE,
                    )
                )
            except CurationError:  # nothing was cut in this project
                return found
            now = str(document.version)
            found += [it for it in page.items if it.document_version == now]
            cursor = page.next_cursor
            if cursor is None:
                return found


class _Look(_Now):
    """One pass over all rows behind a live version, and the newer ones of its line."""

    def __init__(
        self,
        parts: DataParts,
        version: Version,
        without: Collection[str],
        without_rows: Collection[bytes] = (),
    ) -> None:
        super().__init__(parts, version.project_id, without)
        self._version = version
        self._without_rows = without_rows
        self.names: dict[str, str] = {}
        self.own, self.newer = self._dataset_versions()

    def rows(self) -> Iterator[_Seen]:
        """The newer ones come second, so that only what the model has not learnt is new."""
        taken_out = self._taken_out()
        seen: set[bytes] = set()
        for versions, is_new in ((self.own, False), (self.newer, True)):
            for version in versions:
                for some in batched(self._parts.datasets.iter_rows(version.id), _AT_ONCE):
                    # A row for testing never trains, also not after its test set was deleted.
                    fresh = []
                    for row in some:
                        key = bytes.fromhex(row.content_digest)
                        if row.split is not Split.TEST and key not in seen:
                            seen.add(key)
                            fresh.append((key, row))
                    cited = [it for _, row in fresh for it in row.citations]
                    self.get_to_know(cited)
                    for it in cited:
                        self.names.setdefault(it.document_id, it.document_name)
                    for key, row in fresh:
                        was_removed = key in taken_out or key in self._without_rows
                        holds = not was_removed and self.holds(row.citations)
                        yield _Seen(row, is_new, holds, was_removed)

    def _dataset_versions(self) -> tuple[list[DatasetVersion], list[DatasetVersion]]:
        """What the live version, and each one that it went on from, was trained on. Then the
        frozen ones since then."""
        datasets, registry = self._parts.datasets, self._parts.registry
        ids: dict[str, None] = {}
        version: Version | None = self._version
        for _ in range(_MOST_PARENTS):
            if version is None:
                break
            ids |= dict.fromkeys(it.dataset_version_id for it in version.datasets)
            parent = version.parent_version_id
            version = None if parent is None else registry.get(parent)
        own = [it for id in ids if (it := self._still_there(id)) is not None]
        frozen = [it.frozen_at for it in own if it.frozen_at is not None]
        since = max(frozen, default=self._version.registered_at)
        newer: dict[str, DatasetVersion] = {}
        for it in datasets.list_versions(line_id=self._version.line_id):
            is_newer = it.frozen_at is not None and it.frozen_at > since
            if it.state is VersionState.FROZEN and it.id not in ids and is_newer:
                newer.setdefault(it.dataset_id, it)
        return own, list(newer.values())

    def _still_there(self, dataset_version_id: str) -> DatasetVersion | None:
        """A removal deletes the rows of a version that somebody decided to keep for a while."""
        try:
            return self._parts.datasets.get_version(dataset_version_id)
        except DatasetGoneError:
            return None

    def _taken_out(self) -> frozenset[bytes]:
        """Rows that somebody removed from a dataset after the training. They were wrong."""
        newer = {it.dataset_id: it for it in self.newer}
        out: set[bytes] = set()
        for version in self.own:
            now = newer.get(version.dataset_id)
            if now is None or now.number < version.number:
                continue
            rows = self._parts.datasets.iter_rows
            kept = {bytes.fromhex(row.content_digest) for row in rows(now.id)}
            out |= {
                key
                for row in rows(version.id)
                if (key := bytes.fromhex(row.content_digest)) not in kept
            }
        return frozenset(out)

    def without_rows(self, document_ids: Sequence[str], count: _Count) -> tuple[Chunk, ...]:
        """New passages that nobody has written a row for. One that the document had before
        without a row is not new."""
        found = []
        for id in document_ids:
            document = self.known[id].document
            if document is None or self.known[id].passages is None:
                continue
            before = self._text_before(id, count.newest[id])
            found += [
                chunk
                for chunk in self.cut(document)
                if digest_of(chunk.text) not in count.cited and _flat(chunk.text) not in before
            ]
        return tuple(found)

    def _text_before(self, document_id: str, version: str) -> str:
        try:
            text = self._parts.sources.get_text(document_id, version=int(version))
        except (SourcesError, ValueError):
            return ""
        return _flat(text.text)


def documents_now(sources: Sources, ids: Sequence[str]) -> dict[str, Document | None]:
    """None for a document that this workspace does not have."""
    found: dict[str, Document | None] = dict.fromkeys(ids)
    if not found:
        return found  # a filter without IDs means every document
    cursor = None
    wanted = DocumentFilter(document_ids=tuple(ids), states=())
    while True:
        page = sources.list_documents(wanted, cursor=cursor, limit=MAX_LIMIT)
        found |= {it.id: it for it in page.items}
        cursor = page.next_cursor
        if cursor is None:
            return found


def digest_of(text: str) -> str:
    """As in ``Citation.chunk_digest``."""
    return hashlib.sha256(text.encode()).hexdigest()


def effect_on(document: Document | None, version: str) -> DocumentEffect | None:
    """How a document stands to the version that a row was made from. None: as it was, or a
    document that this workspace never had, such as one behind an imported row."""
    if document is None:
        return None
    if document.state is DocumentState.DELETED or document.state in _OUT:
        return DocumentEffect.GONE
    if str(document.version) == version:
        return None
    if document.state is not DocumentState.READY:
        return DocumentEffect.NOT_READABLE
    return DocumentEffect.CHANGED


def detail_of(document: Document | None, effect: DocumentEffect, version: str) -> str:
    if document is None or (effect is DocumentEffect.GONE and document.state not in _OUT):
        is_deleted = document is not None and document.state is DocumentState.DELETED
        return "Deleted at its source." if is_deleted else "Left out for this refresh."
    if effect is DocumentEffect.GONE:
        return document.state_reason or "Taken out."
    if effect is DocumentEffect.NOT_READABLE:
        why = document.state_reason or "It waits to be read."
        return f"Version {document.version} cannot be used yet. {why}"
    return f"Version {version} is now version {document.version}."


def _mark(document: Document | None) -> str:
    return "" if document is None else f"{document.state.value}:{document.version}"


def _newer(one: str, other: str) -> str:
    """Of two versions of a document."""
    return max(one, other, key=lambda it: int(it) if it.isascii() and it.isdigit() else -1)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _group(row: DatasetRow) -> _Group:
    """The sample has the same share of each, so that no category is forgotten."""
    return row.kind.value, row.category or "", row.split.value


def _number(seed: str, row: DatasetRow) -> int:
    """The same row has the same number each time, and nobody can choose which one is low."""
    whole = hashlib.sha256(f"{seed}:{row.content_digest}".encode()).digest()
    return int.from_bytes(whole[:8])


def _size(rows: int, percent: int) -> int:
    """Rounded up, so that at least one row of each category stays."""
    return -(-rows * percent // 100)


def copy_of(row: DatasetRow) -> NewRow:
    return NewRow(
        kind=row.kind,
        messages=row.messages,
        origin=row.origin,
        chosen=row.chosen,
        rejected=row.rejected,
        tools=row.tools,
        category=row.category,
        split=row.split,
        purpose=row.purpose,
        synthetic=row.synthetic,
        citations=row.citations,
        teacher=row.teacher,
        written_by=row.written_by,
        preference=row.preference,
    )

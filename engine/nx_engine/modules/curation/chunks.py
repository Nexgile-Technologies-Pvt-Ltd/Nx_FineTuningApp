"""Cuts the documents of a project into chunks and keeps them (CUR-6).

A chunk set holds everything that was cut with the same settings. A run brings the set
up to date: it cuts what is new or has changed, and leaves the rest. Chunks never change
and are never deleted, so a dataset can always read what it was made from.

Chunks are listed only while they are what a run would make today. When a rule for
personal data, a category or the document changes, or the document may not be used any
more, its chunks leave the list at once, and not only after the next run.
"""

from __future__ import annotations

import base64
import binascii
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import batched
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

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
from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import (
    MAX_LIMIT,
    Document,
    DocumentFilter,
    Sources,
    SourcesError,
    iter_documents,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from . import originals, settings
from .by_hand.replay import Tools, replay
from .categories import Categories
from .chunking.blocks import Places, to_cut
from .chunking.cut import ChunkSettings, ChunkSettingsError, CutMethod, CutResult, cut
from .classification import Classification
from .content_id import content_id
from .duplicates import Duplicates
from .models import (
    Base,
    ChunkEditRow,
    ChunkRow,
    ChunkSetRow,
    CutRow,
    DatasetChunkRow,
    DatasetUseRow,
)
from .old_versions import OldVersions
from .runs import Progress
from .screening import CleanDocument, DocumentHeldError, Screening

STEP = "chunks"

#: Documents that a preview cuts to show the sizes (proposed).
PREVIEW_DOCUMENTS = 20
PREVIEW_CHUNKS = 30


class Waiting(StrEnum):
    """Why a document gives no chunks."""

    HELD = "held"
    NOT_SORTED = "not_sorted"
    COPY = "copy"
    #: The owner confirmed that a newer version applies now.
    RETIRED = "retired"
    #: It is ready, but its text cannot be read now.
    NOT_READABLE = "not_readable"
    #: The text is empty.
    NO_TEXT = "no_text"
    #: A person dropped all of its chunks.
    DROPPED = "dropped"
    #: The user deleted the original. The chunks that were cut before stay in use.
    ORIGINAL_DELETED = "original_deleted"


WAITING_TITLES: Mapping[Waiting, str] = {
    Waiting.HELD: "On hold because of personal data",
    Waiting.COPY: "Removed as a duplicate",
    Waiting.RETIRED: "Replaced by a newer version",
    Waiting.ORIGINAL_DELETED: "Original deleted, so it cannot be cut again",
    Waiting.NOT_SORTED: "Without a category",
    Waiting.NOT_READABLE: "Text cannot be read now",
    Waiting.NO_TEXT: "Without text",
    Waiting.DROPPED: "Not used, because a person dropped all of its chunks",
}


class ChunkSettingsNotValidError(InvalidError):
    code = "curation.chunk_settings_not_valid"


@dataclass(frozen=True, slots=True)
class Standing:
    """What a document would give when it was cut now."""

    #: As the list of this project gives it.
    document: Document
    redaction_version: str
    category_id: str | None
    category_name: str | None
    #: Why it may not be cut, the reason that counts first. Empty when it may be cut.
    reasons: tuple[Waiting, ...] = ()

    @property
    def version(self) -> int:
        return self.document.version

    @property
    def waiting(self) -> Waiting | None:
        return next(iter(self.reasons), None)


@dataclass(frozen=True, slots=True)
class Today:
    """What became of every document."""

    now: Mapping[str, Standing]
    #: The documents in use, with their cut.
    fresh: Mapping[str, CutRow]
    #: The documents that give no chunks, and every reason.
    waiting: Mapping[str, tuple[Waiting, ...]]
    #: The documents that a run would cut.
    to_cut: Set[str]
    stale: Mapping[StaleReason, int]


@dataclass(frozen=True, slots=True)
class Sizes:
    """How large chunks are, in tokens."""

    chunks: int
    tokens: int
    smallest: int
    median: int
    largest: int
    #: Chunks above the size of the settings, because a small rest joined them.
    above_size: int
    #: First size, last size and number of chunks of each bar.
    bars: tuple[tuple[int, int, int], ...]


@dataclass(frozen=True, slots=True)
class PreviewDocument:
    id: str
    name: str
    #: The size of each chunk in tokens.
    sizes: tuple[int, ...]
    fell_back_to_window: bool


@dataclass(frozen=True, slots=True)
class Preview:
    """What the settings would do to some documents. Nothing is stored."""

    documents: tuple[PreviewDocument, ...]
    #: All documents that a run would cut.
    usable: int
    sizes: Sizes
    shown_document_id: str | None
    chunks: tuple[Chunk, ...]


@dataclass(frozen=True, slots=True)
class SetState:
    """Is the set in use up to date?"""

    #: Documents whose chunks are listed.
    documents: int
    chunks: int
    #: Documents that a run would cut, because they are new or have changed.
    to_cut: int
    #: Documents whose chunks are not listed any more, by reason.
    stale: Mapping[StaleReason, int]
    #: Documents that give no chunks, by reason.
    waiting: Mapping[Waiting, int]
    #: Documents in use that have no headings, although the user asked for them.
    no_headings: int
    #: Documents in use whose original the user deleted. Nobody can cut them another way.
    no_original: int


@dataclass(frozen=True, slots=True)
class AffectedDataset:
    """A dataset version, and how many of its chunks are out of date."""

    dataset_version_id: str
    name: str
    chunks: int
    stale: Mapping[StaleReason, int]


@dataclass(frozen=True, slots=True)
class DatasetWithDocument:
    """A dataset version, and how many of its chunks come from one document."""

    dataset_version_id: str
    name: str
    chunks: int


def read_settings(value: Mapping[str, Any]) -> ChunkSettings:
    """Settings from a form or from the database, checked."""
    try:
        return ChunkSettings(
            method=CutMethod(value["method"]),
            size=value["size"],
            overlap=value["overlap"],
            smallest=value.get("smallest"),
        )
    except ChunkSettingsError as error:
        raise ChunkSettingsNotValidError(error.detail, next_step=error.next_step) from error


class Chunks:
    def __init__(
        self,
        screening: Screening,
        categories: Categories,
        classification: Classification,
        duplicates: Duplicates,
        old_versions: OldVersions,
    ) -> None:
        self._screening = screening
        self._categories = categories
        self._classification = classification
        self._duplicates = duplicates
        self._old_versions = old_versions

    # ---- Settings and sets -------------------------------------------------------------

    def settings(self, project_id: str) -> ChunkSettings:
        """What the user chose last."""
        value = settings.load(project_id, STEP)
        return read_settings(value) if value else ChunkSettings()

    def save_settings(self, project_id: str, new: ChunkSettings) -> None:
        if new == self.settings(project_id):
            return
        with db.session() as session:
            settings.save(session, project_id, STEP, new.as_dict(), {**new.as_dict()})

    def sets(self, project_id: str) -> list[ChunkSetRow]:
        """Every finished set. The one in use comes first."""
        with db.read_session() as session:
            return list(
                session.scalars(
                    sa.select(ChunkSetRow)
                    .where(
                        ChunkSetRow.project_id == project_id, ChunkSetRow.finished_at.is_not(None)
                    )
                    .order_by(ChunkSetRow.finished_at.desc(), ChunkSetRow.number.desc())
                )
            )

    def set_in_use(self, project_id: str) -> ChunkSetRow | None:
        """The set that datasets are made from."""
        return self._set(project_id, None)

    def _set(self, project_id: str, chunk_set_id: str | None) -> ChunkSetRow | None:
        found = self.sets(project_id)
        if chunk_set_id is None:
            return found[0] if found else None
        return next((row for row in found if row.id == chunk_set_id), None)

    def _open_set(self, project_id: str, now: ChunkSettings) -> ChunkSetRow:
        """The set for these settings, which is made when it is not there."""
        with db.session() as session:
            row = session.scalar(
                sa.select(ChunkSetRow).where(
                    ChunkSetRow.project_id == project_id,
                    ChunkSetRow.settings_version == now.version,
                )
            )
            if row is None:
                last = session.scalar(
                    sa.select(sa.func.max(ChunkSetRow.number)).where(
                        ChunkSetRow.project_id == project_id
                    )
                )
                row = ChunkSetRow(
                    id=new_id(),
                    project_id=project_id,
                    number=(last or 0) + 1,
                    settings=now.as_dict(),
                    settings_version=now.version,
                    created_at=utc_now(),
                    finished_at=None,
                    sizes=[],
                )
                session.add(row)
            return row

    # ---- What holds today --------------------------------------------------------------

    def standings(
        self, project_id: str, document_ids: Iterable[str] | None = None
    ) -> dict[str, Standing]:
        """What each document would give now.

        Missing is a document that is not ready, unless the user deleted its original.
        """
        redaction = self._screening.redaction_version(project_id)
        names = {row.id: row.name for row in self._categories.active(project_id)}
        removed = self._duplicates.removed(project_id)
        retired = self._old_versions.retired(project_id)
        sources = registry.get(Sources)
        if document_ids is None:
            documents = list(iter_documents(sources, DocumentFilter(project_id=project_id)))
        else:
            documents = [
                document
                for some in batched(dict.fromkeys(document_ids), MAX_LIMIT)
                for document in iter_documents(
                    sources, DocumentFilter(project_id=project_id, document_ids=some)
                )
            ]
        without_text = originals.deleted(project_id, document_ids)
        documents = [d for d in documents if d.id not in without_text] + [*without_text.values()]
        found: dict[str, Standing] = {}
        for group in batched(documents, 500):
            ids = [document.id for document in group]
            usable = self._classification.usable(project_id, ids)
            held = self._screening.held(project_id, ids)
            for document in group:
                category = usable.get(document.id)
                category_id = category_name = None
                if category is not None and category.only_version in (None, document.version):
                    category_id = category.category_id
                    category_name = names.get(category_id)
                reasons = {
                    Waiting.HELD: document.id in held,
                    Waiting.COPY: document.id in removed,
                    Waiting.RETIRED: document.id in retired,
                    Waiting.ORIGINAL_DELETED: document.id in without_text,
                    Waiting.NOT_SORTED: category_name is None,
                }
                found[document.id] = Standing(
                    replace(document, project_id=project_id),
                    redaction,
                    category_id,
                    category_name,
                    tuple(reason for reason, holds in reasons.items() if holds),
                )
        return found

    # ---- Cut ---------------------------------------------------------------------------

    def cut_all(self, project_id: str, progress: Progress) -> None:
        """Bring the set of the chosen settings up to date, and use it from then on."""
        chosen = self.settings(project_id)
        chunk_set = self._open_set(project_id, chosen)
        now = self.standings(project_id)
        progress.total = len(now)
        known = {row.document_id: row for row in self._current_cuts(chunk_set.id)}
        # Never let the old text of a document stand next to the new text of others.
        old = [
            row.id
            for row in known.values()
            if (standing := now.get(row.document_id)) is None or _reasons(row, standing)
        ]
        for some in batched(old, 500):
            with db.session() as session:
                session.execute(sa.update(CutRow).where(CutRow.id.in_(some)).values(current=False))
        outdated = set(old)
        edited = _with_edits(project_id)
        for document_id, standing in now.items():
            up_to_date = document_id in known and known[document_id].id not in outdated
            if up_to_date and document_id in edited:
                # Somebody may have changed it by hand while another set was in use.
                known[document_id] = self.replay(known[document_id])
            elif not up_to_date and standing.waiting is Waiting.ORIGINAL_DELETED:
                up_to_date = self._take_over(chunk_set, standing)
            if up_to_date and document_id in known and not known[document_id].chunk_count:
                progress.counts[_without_chunks(known[document_id])] += 1
            elif up_to_date:
                progress.counts["kept"] += 1
            elif standing.waiting is not None:
                progress.counts[standing.waiting] += 1
            else:
                progress.counts[self._cut_one(chunk_set, chosen, document_id, standing)] += 1
            progress.step()
        with db.session() as session:
            sizes = _count_sizes(session, chunk_set.id)
            row = session.get_one(ChunkSetRow, chunk_set.id)
            row.finished_at = utc_now()
            row.sizes = [[size, count] for size, count in sorted(sizes.items())]
            registry.get(Security).audit.record(
                "curation.chunks_cut",
                "chunk_set",
                chunk_set.id,
                {
                    "number": row.number,
                    "settings_version": row.settings_version,
                    "chunk_count": sum(sizes.values()),
                    "cut_count": progress.counts["cut"],
                    "kept_count": progress.counts["kept"],
                    "left_out_count": sum(progress.counts[reason] for reason in Waiting),
                },
                project_id=project_id,
                session=session,
            )
        progress.counts["chunks"] = sum(sizes.values())

    def _take_over(self, chunk_set: ChunkSetRow, standing: Standing) -> bool:
        """Use the chunks that are there, because nobody can cut this document again.

        They only get the category of today. After new rules for personal data they are lost.
        """
        tools = self.tools(standing.document.project_id)
        with db.session() as session:
            rows = session.scalars(
                sa.select(CutRow)
                .where(
                    CutRow.chunk_set_id == chunk_set.id,
                    CutRow.document_id == standing.document.id,
                )
                .order_by(CutRow.created_at.desc())
            )
            usable = {_reasons(row, standing): row for row in reversed(list(rows))}
            row = usable.get(()) or usable.get((StaleReason.CATEGORY_CHANGED,))
            if row is None or standing.category_name is None:
                return False
            basis = _basis(standing, standing.redaction_version, chunk_set.settings_version)
            there = session.get(CutRow, content_id("cut", *basis))
            if there is None:
                there = _copied(
                    row,
                    id=content_id("cut", *basis),
                    category_id=standing.category_id,
                    category_name=standing.category_name,
                    created_at=utc_now(),
                )
                chunks = session.scalars(
                    sa.select(ChunkRow).where(ChunkRow.cut_id == row.id, ChunkRow.edit_id.is_(None))
                )
                session.add_all(
                    _copied(
                        chunk,
                        id=content_id("chunk", *basis, str(chunk.ordinal), chunk.text),
                        cut_id=there.id,
                        in_use=True,
                    )
                    for chunk in list(chunks)
                )
                session.add(there)
            there.current = True
            session.flush()
            replay(session, there, tools)
        return True

    def _cut_one(
        self, chunk_set: ChunkSetRow, chosen: ChunkSettings, document_id: str, standing: Standing
    ) -> str:
        try:
            clean = self._screening.clean_document(standing.document)
        except DocumentHeldError:
            return Waiting.HELD
        except SourcesError:
            return Waiting.NOT_READABLE
        result = cut(to_cut(clean), chosen)
        # Also when it has no text: then the app knows that it has looked at this version.
        row, chunks = _rows(chunk_set.id, chosen.version, clean, standing, result)
        tools = self.tools(clean.project_id, clean)
        with db.session() as session:
            session.execute(
                sa.update(CutRow)
                .where(
                    CutRow.chunk_set_id == chunk_set.id,
                    CutRow.document_id == document_id,
                    CutRow.current,
                )
                .values(current=False)
            )
            there = session.get(CutRow, row.id)
            if there is not None:
                there.current = True  # The document is again as it was once.
            else:
                session.add(row)
                session.add_all(chunks)
                there = row
            session.flush()
            replay(session, there, tools)
        return "cut" if there.chunk_count else _without_chunks(there)

    def tools(self, project_id: str, clean: CleanDocument | None = None) -> Tools:
        """Load this before a session begins, because it can take a moment."""
        check = self._screening.for_typed_text(project_id)
        return Tools(
            typed=lambda text, before: check(text, before).text,
            types=self._screening.rules(project_id).rules.types(),
            clean=clean,
        )

    def clean_if_there(self, cut: CutRow) -> CleanDocument | None:
        """The document in the version of this cut, if it can still be read."""
        try:
            document = registry.get(Sources).get_document(
                cut.document_id, version=cut.document_version
            )
            return self._screening.clean_document(replace(document, project_id=cut.project_id))
        except (DocumentHeldError, SourcesError):
            return None

    def replay(self, row: CutRow) -> CutRow:
        """Bring one cut to what the changes by hand say now."""
        tools = self.tools(row.project_id, self.clean_if_there(row))
        with db.session() as session:
            row = session.get_one(CutRow, row.id)
            replay(session, row, tools)
        return row

    def preview(
        self, project_id: str, chosen: ChunkSettings, document_id: str | None = None
    ) -> Preview:
        """Cut some documents, spread over the whole project, and show the result."""
        usable = [
            key for key, standing in self.standings(project_id).items() if standing.waiting is None
        ]
        count = min(PREVIEW_DOCUMENTS, len(usable))
        sample = [usable[place * len(usable) // count] for place in range(count)]
        if document_id is not None and document_id not in sample:
            if document_id not in usable:
                raise NotFoundError(
                    "This document gives no chunks now.",
                    next_step="Choose another document.",
                    code="curation.document_not_usable",
                )
            sample[-1:] = [document_id]
        documents, sizes, shown = [], Counter[int](), None
        chunks: tuple[Chunk, ...] = ()
        now = self.standings(project_id, sample)
        for key in sample:
            try:
                clean = self._screening.clean_document(now[key].document)
            except (DocumentHeldError, SourcesError, KeyError):
                continue
            result = cut(to_cut(clean), chosen)
            tokens = tuple(item.tokens for item in result.cuts)
            sizes.update(tokens)
            documents.append(PreviewDocument(key, clean.name, tokens, result.fell_back_to_window))
            if key == document_id or (document_id is None and shown is None and result.cuts):
                shown = key
                row, rows = _rows("preview", chosen.version, clean, now[key], result)
                chunks = tuple(chunk_of(item, row) for item in rows[:PREVIEW_CHUNKS])
        return Preview(tuple(documents), len(usable), measure(sizes, chosen.size), shown, chunks)

    # ---- Read --------------------------------------------------------------------------

    def list_chunks(
        self,
        filter: ChunkFilter,
        *,
        only: ChunkFlag | None = None,
        sizes: tuple[int, int] | None = None,
    ) -> ChunkPage:
        """See `contracts/curation.py`.

        A person can also look at the chunks with one flag, or with a size in tokens
        between two numbers.
        """
        if not 1 <= filter.limit <= MAX_PAGE_SIZE:
            raise InvalidFilterError(
                f"The page size is {filter.limit}, but it must be from 1 to {MAX_PAGE_SIZE}.",
                f"Ask for at most {MAX_PAGE_SIZE} chunks and follow next_cursor.",
            )
        after = _read_cursor(filter.cursor)
        chunk_set = self._set(filter.project_id, filter.chunk_set_id)
        if chunk_set is None:
            return ChunkPage(())
        found: list[Chunk] = []
        last = ""
        for cuts in self._listed_cuts(chunk_set.id, filter, after[0] if after else ""):
            if only is ChunkFlag.NO_HEADINGS:
                cuts = [row for row in cuts if row.no_headings]
            clusters = self._duplicates.cluster_of([row.document_id for row in cuts])
            by_id = {row.id: row for row in cuts}
            query = (
                sa.select(ChunkRow)
                .join(CutRow, CutRow.id == ChunkRow.cut_id)
                .where(ChunkRow.cut_id.in_(by_id), ChunkRow.in_use)
                .order_by(CutRow.document_id, ChunkRow.ordinal, ChunkRow.part)
                .limit(filter.limit + 1 - len(found))
            )
            if after is not None:
                query = query.where(
                    sa.or_(
                        CutRow.document_id > after[0],
                        ChunkRow.ordinal > after[1],
                        sa.and_(ChunkRow.ordinal == after[1], ChunkRow.part > after[2]),
                    )
                )
            with db.read_session() as session:
                for row in session.scalars(_narrow(query, filter, only, sizes)):
                    cut_row = by_id[row.cut_id]
                    found.append(chunk_of(row, cut_row, clusters.get(cut_row.document_id)))
                    if len(found) == filter.limit:
                        last = _write_cursor(cut_row.document_id, row.ordinal, row.part)
            if len(found) > filter.limit:
                return ChunkPage(tuple(found[: filter.limit]), last)
        return ChunkPage(tuple(found))

    def _listed_cuts(
        self, chunk_set_id: str, filter: ChunkFilter, first: str
    ) -> Iterator[list[CutRow]]:
        """The cuts whose chunks may be used now, in the order of the list."""
        query = sa.select(CutRow).where(CutRow.chunk_set_id == chunk_set_id, CutRow.current)
        if filter.category_ids:
            query = query.where(CutRow.category_id.in_(filter.category_ids))
        if filter.document_ids:
            query = query.where(CutRow.document_id.in_(filter.document_ids))
        if ChunkFlag.NO_HEADINGS in filter.without_flags:
            query = query.where(~CutRow.no_headings)
        query = query.order_by(CutRow.document_id).limit(MAX_LIMIT)
        with db.read_session() as session:
            rows = list(session.scalars(query.where(CutRow.document_id >= first)))
        while rows:
            now = self.standings(filter.project_id, [row.document_id for row in rows])
            fresh = [
                row
                for row in rows
                if row.document_id in now and not _reasons(row, now[row.document_id])
            ]
            if fresh:
                yield fresh
            if len(rows) < MAX_LIMIT:
                return
            with db.read_session() as session:
                rows = list(session.scalars(query.where(CutRow.document_id > rows[-1].document_id)))

    def get_chunk(self, chunk_id: str) -> Chunk:
        with db.read_session() as session:
            row = session.get(ChunkRow, chunk_id)
            cut_row = None if row is None else session.get_one(CutRow, row.cut_id)
        if row is None or cut_row is None:
            raise _not_found(chunk_id)
        clusters = self._duplicates.cluster_of([cut_row.document_id])
        return chunk_of(row, cut_row, clusters.get(cut_row.document_id))

    def state(self, project_id: str) -> SetState:
        """Compare the set in use with what a run would make now."""
        today = self.today(project_id)
        fresh = today.fresh.values()
        return SetState(
            documents=len(fresh),
            chunks=sum(row.chunk_count for row in fresh),
            to_cut=len(today.to_cut),
            stale=today.stale,
            waiting=Counter(reasons[0] for reasons in today.waiting.values()),
            no_headings=sum(row.no_headings for row in fresh),
            no_original=sum(
                Waiting.ORIGINAL_DELETED in today.now[key].reasons for key in today.fresh
            ),
        )

    def today(self, project_id: str) -> Today:
        """Every document, and what became of it."""
        chunk_set = self._set(project_id, None)
        now = self.standings(project_id)
        cuts = [] if chunk_set is None else self._current_cuts(chunk_set.id)
        stale: Counter[StaleReason] = Counter()
        fresh: dict[str, CutRow] = {}
        waiting: dict[str, tuple[Waiting, ...]] = {}
        for row in cuts:
            reasons = _reasons(row, now.get(row.document_id))
            stale.update(reasons)
            if not reasons and row.chunk_count:
                fresh[row.document_id] = row
            elif not reasons:
                waiting[row.document_id] = (_without_chunks(row),)
        waiting |= {
            key: standing.reasons
            for key, standing in now.items()
            if standing.reasons and key not in fresh
        }
        return Today(now, fresh, waiting, now.keys() - fresh.keys() - waiting.keys(), stale)

    @staticmethod
    def _current_cuts(chunk_set_id: str, document_ids: Sequence[str] | None = None) -> list[CutRow]:
        query = sa.select(CutRow).where(CutRow.chunk_set_id == chunk_set_id, CutRow.current)
        if document_ids is not None:
            query = query.where(CutRow.document_id.in_(document_ids))
        with db.read_session() as session:
            return list(session.scalars(query))

    def up_to_date(self, project_id: str, document_ids: Sequence[str] | None = None) -> set[str]:
        """The documents whose chunks are what a run would make now."""
        chunk_set = self._set(project_id, None)
        if chunk_set is None:
            return set()
        now = self.standings(project_id, document_ids)
        return {
            row.document_id
            for row in self._current_cuts(chunk_set.id, document_ids)
            if row.chunk_count and not _reasons(row, now.get(row.document_id))
        }

    def current_cut(self, project_id: str, document_id: str) -> CutRow | None:
        """The newest cut of this document in the set that datasets use."""
        chunk_set = self._set(project_id, None)
        return (
            next(iter(self._current_cuts(chunk_set.id, [document_id])), None) if chunk_set else None
        )

    def cut_in_use(self, project_id: str, document_id: str) -> CutRow | None:
        """The same, but only when its chunks may be used now."""
        row = self.current_cut(project_id, document_id)
        now = self.standings(project_id, [document_id]).get(document_id)
        return None if row is None or _reasons(row, now) else row

    def context(self, chunk_id: str, around: int = 400) -> tuple[Chunk, str, str]:
        """A chunk with the redacted text before and after it, in the version that was cut.

        Raises `DocumentHeldError` when the document is on hold by now.
        """
        chunk = self.get_chunk(chunk_id)
        document = registry.get(Sources).get_document(
            chunk.document_id, version=int(chunk.document_version)
        )
        clean = self._screening.clean_document(replace(document, project_id=chunk.project_id))
        start = clean.redacted.from_source(chunk.position.start)
        end = clean.redacted.from_source(chunk.position.end)
        before = clean.text[max(0, start - around) : start]
        return chunk, before, clean.text[end : end + around]

    # ---- Datasets ----------------------------------------------------------------------

    def get_stale_chunks(self, chunk_ids: Sequence[str]) -> dict[str, tuple[StaleReason, ...]]:
        cut_of: dict[str, str] = {}
        cuts: dict[str, CutRow] = {}
        by_hand: set[str] = set()
        with db.read_session() as session:
            for some in batched(dict.fromkeys(chunk_ids), 500):
                cut_of |= _cuts_of(session, some)
                by_hand.update(
                    session.scalars(
                        sa.select(ChunkRow.id).where(ChunkRow.id.in_(some), ~ChunkRow.in_use)
                    )
                )
            for some in batched(set(cut_of.values()), 500):
                rows = session.scalars(sa.select(CutRow).where(CutRow.id.in_(some)))
                cuts |= {row.id: row for row in rows}
        for chunk_id in chunk_ids:
            if chunk_id not in cut_of:
                raise _not_found(chunk_id)
        of_cut = self._stale_cuts(cuts.values())
        reasons = {
            chunk_id: of_cut[cut_of[chunk_id]] + _BY_HAND[chunk_id not in by_hand]
            for chunk_id in chunk_ids
        }
        return {chunk_id: found for chunk_id, found in reasons.items() if found}

    def _stale_cuts(self, cuts: Iterable[CutRow]) -> dict[str, tuple[StaleReason, ...]]:
        by_project: defaultdict[str, list[CutRow]] = defaultdict(list)
        for row in cuts:
            by_project[row.project_id].append(row)
        found: dict[str, tuple[StaleReason, ...]] = {}
        for project_id, rows in by_project.items():
            now = self.standings(project_id, [row.document_id for row in rows])
            found |= {row.id: _reasons(row, now.get(row.document_id)) for row in rows}
        return found

    def record_use(self, use: DatasetUse) -> None:
        chunk_ids = list(dict.fromkeys(use.chunk_ids))
        with db.session() as session:
            cut_of: dict[str, str] = {}
            for some in batched(chunk_ids, 500):
                cut_of |= _cuts_of(session, some)
            for chunk_id in chunk_ids:
                if chunk_id not in cut_of:
                    raise _not_found(chunk_id)
            if not chunk_ids:
                return
            project_id = session.get_one(CutRow, cut_of[chunk_ids[0]]).project_id
            session.execute(
                sa.delete(DatasetChunkRow).where(
                    DatasetChunkRow.dataset_version_id == use.dataset_version_id
                )
            )
            session.merge(
                DatasetUseRow(
                    dataset_version_id=use.dataset_version_id,
                    project_id=project_id,
                    dataset_name=use.dataset_name,
                    created_at=utc_now(),
                )
            )
            for some in batched(chunk_ids, 1000):
                session.execute(
                    sa.insert(DatasetChunkRow),
                    [
                        {"dataset_version_id": use.dataset_version_id, "chunk_id": chunk_id}
                        for chunk_id in some
                    ],
                )
            registry.get(Security).audit.record(
                "curation.chunks_used",
                "dataset_version",
                use.dataset_version_id,
                {"chunk_count": len(chunk_ids)},
                project_id=project_id,
                session=session,
            )

    def used_in(self, document_ids: Iterable[str]) -> dict[str, list[DatasetWithDocument]]:
        """The dataset versions that were made from these documents, the newest first."""
        found: defaultdict[str, list[DatasetWithDocument]] = defaultdict(list)
        with db.read_session() as session:
            for some in batched(dict.fromkeys(document_ids), 500):
                rows = session.execute(
                    sa.select(
                        CutRow.document_id,
                        DatasetUseRow.dataset_version_id,
                        DatasetUseRow.dataset_name,
                        sa.func.count(),
                    )
                    .join(ChunkRow, ChunkRow.cut_id == CutRow.id)
                    .join(DatasetChunkRow, DatasetChunkRow.chunk_id == ChunkRow.id)
                    .join(
                        DatasetUseRow,
                        DatasetUseRow.dataset_version_id == DatasetChunkRow.dataset_version_id,
                    )
                    .where(CutRow.document_id.in_(some))
                    .group_by(
                        CutRow.document_id,
                        DatasetUseRow.dataset_version_id,
                        DatasetUseRow.dataset_name,
                        DatasetUseRow.created_at,
                    )
                    .order_by(
                        DatasetUseRow.created_at.desc(), DatasetUseRow.dataset_version_id.desc()
                    )
                )
                for document_id, version_id, name, count in rows:
                    found[document_id].append(DatasetWithDocument(version_id, name, count))
        return dict(found)

    def datasets(self, project_id: str) -> list[AffectedDataset]:
        """Every dataset version made from chunks, with what is out of date in it."""
        with db.read_session() as session:
            uses = list(
                session.scalars(
                    sa.select(DatasetUseRow)
                    .where(DatasetUseRow.project_id == project_id)
                    .order_by(DatasetUseRow.created_at.desc(), DatasetUseRow.dataset_version_id)
                )
            )
            counts: defaultdict[str, dict[tuple[str, bool], int]] = defaultdict(dict)
            rows = session.execute(
                sa.select(
                    DatasetChunkRow.dataset_version_id,
                    ChunkRow.cut_id,
                    ChunkRow.in_use,
                    sa.func.count(),
                )
                .join(ChunkRow, ChunkRow.id == DatasetChunkRow.chunk_id)
                .join(
                    DatasetUseRow,
                    DatasetUseRow.dataset_version_id == DatasetChunkRow.dataset_version_id,
                )
                .where(DatasetUseRow.project_id == project_id)
                .group_by(DatasetChunkRow.dataset_version_id, ChunkRow.cut_id, ChunkRow.in_use)
            )
            for version_id, cut_id, in_use, count in rows:
                counts[version_id][cut_id, in_use] = count
            cuts: list[CutRow] = []
            for some in batched({key for used in counts.values() for key, _ in used}, 500):
                cuts += session.scalars(sa.select(CutRow).where(CutRow.id.in_(some)))
        reasons = self._stale_cuts(cuts)
        found = []
        for use in uses:
            stale: Counter[StaleReason] = Counter()
            for (cut_id, in_use), count in counts[use.dataset_version_id].items():
                for reason in reasons[cut_id] + _BY_HAND[in_use]:
                    stale[reason] += count
            found.append(
                AffectedDataset(
                    use.dataset_version_id,
                    use.dataset_name,
                    sum(counts[use.dataset_version_id].values()),
                    stale,
                )
            )
        return found


# ---- Parts --------------------------------------------------------------------------------


#: What a chunk adds to the reasons of its document, by whether it is in use.
_BY_HAND: Mapping[bool, tuple[StaleReason, ...]] = {
    True: (),
    False: (StaleReason.EDITED_BY_HAND,),
}


def _with_edits(project_id: str) -> set[str]:
    row = ChunkEditRow
    with db.read_session() as session:
        return set(
            session.scalars(
                sa.select(row.document_id).where(row.project_id == project_id).distinct()
            )
        )


def _without_chunks(row: CutRow) -> Waiting:
    return Waiting.DROPPED if row.edit_count else Waiting.NO_TEXT


#: Not even the chunks that are there may be used.
_WITHDRAWN = frozenset({Waiting.HELD, Waiting.COPY, Waiting.RETIRED})


def _reasons(row: CutRow, now: Standing | None) -> tuple[StaleReason, ...]:
    """Every reason why these chunks are not what a run would make now."""
    if now is None:
        return (StaleReason.DOCUMENT_WITHDRAWN,)
    found = []
    if _WITHDRAWN.intersection(now.reasons):
        found.append(StaleReason.DOCUMENT_WITHDRAWN)
    if now.version != row.document_version:
        found.append(StaleReason.DOCUMENT_CHANGED)
    if now.redaction_version != row.redaction_version:
        found.append(StaleReason.REDACTION_RULES_CHANGED)
    # A new version that the model has not read yet has no category. It did not move.
    not_read_yet = now.category_id is None and now.version != row.document_version
    same_category = (now.category_id, now.category_name) == (row.category_id, row.category_name)
    if not same_category and not not_read_yet:
        found.append(StaleReason.CATEGORY_CHANGED)
    return tuple(found)


def _rows(
    chunk_set_id: str,
    settings_version: str,
    clean: CleanDocument,
    standing: Standing,
    result: CutResult,
) -> tuple[CutRow, list[ChunkRow]]:
    """What to store. The IDs come from the content, so the same input gives the same IDs."""
    basis = _basis(standing, clean.redaction_version, settings_version)
    row = CutRow(
        id=content_id("cut", *basis),
        chunk_set_id=chunk_set_id,
        project_id=clean.project_id,
        document_id=clean.document_id,
        document_version=clean.version,
        document_name=clean.name,
        redaction_version=clean.redaction_version,
        category_id=standing.category_id or "",
        category_name=standing.category_name or "",
        current=True,
        no_headings=result.fell_back_to_window,
        chunk_count=len(result.cuts),
        created_at=utc_now(),
    )
    places = Places(clean)
    chunks = []
    for ordinal, item in enumerate(result.cuts):
        place = places.of(item)
        chunks.append(
            ChunkRow(
                id=content_id("chunk", *basis, str(ordinal), item.text),
                cut_id=row.id,
                ordinal=ordinal,
                text=item.text,
                start=place.start,
                end=place.end,
                first_page=place.first_page,
                last_page=place.last_page,
                token_count=item.tokens,
                heading_path=list(item.heading_path),
                kind=item.kind,
                repeated_chars=item.repeated_chars,
                language=place.language,
                redactions=place.redactions,
                harmed=place.harmed,
                unchecked=place.unchecked,
            )
        )
    return row, chunks


def _basis(standing: Standing, redaction_version: str, settings_version: str) -> tuple[str, ...]:
    """All that decides what the chunks of a document are."""
    return (
        standing.document.project_id,
        standing.document.id,
        str(standing.version),
        redaction_version,
        settings_version,
        standing.category_id or "",
        standing.category_name or "",
    )


def _copied[Row: Base](row: Row, **changes: object) -> Row:
    values = {column.key: getattr(row, column.key) for column in type(row).__table__.columns}
    return type(row)(**values | changes)


def chunk_of(row: ChunkRow, cut_row: CutRow, cluster_id: str | None = None) -> Chunk:
    flags = (
        (ChunkFlag.CONTAINS_ADDED_TEXT, row.added),
        (ChunkFlag.EDITED_BY_HAND, row.edit_id is not None),
        (ChunkFlag.REDACTION_HARMS_TEXT, row.harmed),
        (ChunkFlag.PERSONAL_DATA_NOT_CHECKED, row.unchecked),
        (ChunkFlag.NO_HEADINGS, cut_row.no_headings),
    )
    return Chunk(
        id=row.id,
        project_id=cut_row.project_id,
        chunk_set_id=cut_row.chunk_set_id,
        document_id=cut_row.document_id,
        document_version=str(cut_row.document_version),
        document_name=cut_row.document_name,
        ordinal=row.ordinal,
        text=row.text,
        position=SourcePosition(row.start, row.end, row.first_page, row.last_page),
        token_count=row.token_count,
        heading_path=tuple(row.heading_path),
        kind=ChunkKind(row.kind),
        repeated_chars=row.repeated_chars,
        category_id=cut_row.category_id,
        category_name=cut_row.category_name,
        language=row.language,
        duplicate_cluster_id=cluster_id,
        redaction_version=cut_row.redaction_version,
        redactions=dict(row.redactions),
        flags=tuple(flag for flag, on in flags if on),
        places=tuple(SourcePosition(*place) for place in row.places or ()),  # type: ignore[arg-type]
    )


def _narrow(
    query: sa.Select[ChunkRow],
    filter: ChunkFilter,
    only: ChunkFlag | None,
    sizes: tuple[int, int] | None,
) -> sa.Select[ChunkRow]:
    if sizes is not None:
        query = query.where(ChunkRow.token_count.between(*sizes))
    if only is ChunkFlag.REDACTION_HARMS_TEXT:
        query = query.where(ChunkRow.harmed)
    if only is ChunkFlag.PERSONAL_DATA_NOT_CHECKED:
        query = query.where(ChunkRow.unchecked)
    if only is ChunkFlag.EDITED_BY_HAND:
        query = query.where(ChunkRow.edit_id.is_not(None))
    if only is ChunkFlag.CONTAINS_ADDED_TEXT:
        query = query.where(ChunkRow.added)
    if filter.languages:
        query = query.where(ChunkRow.language.in_(filter.languages))
    if filter.kinds:
        query = query.where(ChunkRow.kind.in_(filter.kinds))
    if ChunkFlag.REDACTION_HARMS_TEXT in filter.without_flags:
        query = query.where(~ChunkRow.harmed)
    if ChunkFlag.PERSONAL_DATA_NOT_CHECKED in filter.without_flags:
        query = query.where(~ChunkRow.unchecked)
    if ChunkFlag.EDITED_BY_HAND in filter.without_flags:
        query = query.where(ChunkRow.edit_id.is_(None))
    if ChunkFlag.CONTAINS_ADDED_TEXT in filter.without_flags:
        query = query.where(~ChunkRow.added)
    return query


def _count_sizes(session: Session, chunk_set_id: str) -> dict[int, int]:
    rows = session.execute(
        sa.select(ChunkRow.token_count, sa.func.count())
        .join(CutRow, CutRow.id == ChunkRow.cut_id)
        .where(CutRow.chunk_set_id == chunk_set_id, CutRow.current, ChunkRow.in_use)
        .group_by(ChunkRow.token_count)
    )
    return {size: count for size, count in rows}


def _cuts_of(session: Session, chunk_ids: Sequence[str]) -> dict[str, str]:
    rows = session.execute(
        sa.select(ChunkRow.id, ChunkRow.cut_id).where(ChunkRow.id.in_(chunk_ids))
    )
    return {chunk_id: cut_id for chunk_id, cut_id in rows}


BARS = 10


def measure(sizes: Mapping[int, int], size: int) -> Sizes:
    """The distribution of sizes. Ten bars go up to the size of the settings."""
    chunks = sum(sizes.values())
    if chunks == 0:
        return Sizes(0, 0, 0, 0, 0, 0, ())
    width = max(1, -(-size // BARS))
    in_bar: Counter[int] = Counter()
    seen, median = 0, 0
    for tokens, count in sorted(sizes.items()):
        in_bar[max(0, tokens - 1) // width] += count
        if seen < (chunks + 1) // 2 <= seen + count:
            median = tokens
        seen += count
    last = max(max(in_bar), BARS - 1)
    return Sizes(
        chunks=chunks,
        tokens=sum(tokens * count for tokens, count in sizes.items()),
        smallest=min(sizes),
        median=median,
        largest=max(sizes),
        above_size=sum(count for tokens, count in sizes.items() if tokens > size),
        bars=tuple((bar * width + 1, (bar + 1) * width, in_bar[bar]) for bar in range(last + 1)),
    )


def _not_found(chunk_id: str) -> ChunkNotFoundError:
    return ChunkNotFoundError(
        f"There is no chunk with the ID {chunk_id}.",
        "List the chunks of the project and use one of their IDs.",
    )


def _write_cursor(document_id: str, ordinal: int, part: int) -> str:
    return base64.urlsafe_b64encode(f"{ordinal}:{part}:{document_id}".encode()).decode()


def _read_cursor(cursor: str | None) -> tuple[str, int, int] | None:
    if cursor is None:
        return None
    try:
        text = base64.b64decode(cursor.encode(), altchars=b"-_", validate=True).decode()
        ordinal, part, document_id = text.split(":", 2)
        if not document_id or int(ordinal) < 0 or int(part) < 0:
            raise ValueError(cursor)
        return document_id, int(ordinal), int(part)
    except (binascii.Error, ValueError):
        raise InvalidFilterError(
            "The cursor is not one that this list returned.",
            "Start again without a cursor.",
        ) from None

"""Finds the map in the chunks: where each term stands, and which passages are not there any more (CUR-9, CUR-12)."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import batched

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import THE_APP, Security
from nx_engine.core import db, registry

from .by_hand.replay import own_text
from .chunking.sentences import split_sentences
from .chunks import Chunks
from .concept_map import BackToDraft, EntryOrigin, EntryState, delete_entries, rank_of
from .concepts.matching import (
    Finder,
    Meaning,
    Place,
    best_sentence,
    choose_meaning,
    nearest,
    sentences_with,
)
from .concepts.terms import EntryKind
from .map_draft import passage_row
from .models import ChunkRow, CutRow, MapEntryRow, MapPassageRow
from .runs import Progress
from .screening import Screening

MOST_PASSAGES = 3
"""So many passages, each from another document, for an entry that a file or a person brought."""
ROUND = 50


@dataclass(slots=True)
class _Seen:
    chunks: int = 0
    passages: dict[str, tuple[str, str]] = field(default_factory=dict)
    """By document: the chunk, and the sentences with it."""


class MapLook:
    def __init__(self, screening: Screening, chunks: Chunks) -> None:
        self._screening = screening
        self._chunks = chunks

    # ---- Where does each term stand? -----------------------------------------------------

    def look(self, project_id: str, progress: Progress) -> Counter[str]:
        """Count the chunks with each entry, and keep some passages of those without a source.

        Returns how many terms are found and not found.
        """
        self.settle(project_id)
        cuts = list(self._chunks.today(project_id).fresh.values())
        progress.total += len(cuts)
        with db.read_session() as session:
            row = MapEntryRow
            rows = session.scalars(
                sa.select(row).where(row.project_id == project_id, row.state != EntryState.REJECTED)
            ).all()
        if not rows:
            progress.step(len(cuts))
            return Counter()
        search = _Search(rows)
        for some in batched(cuts, ROUND):
            for cut, chunk in _chunks_of(some):
                search.read(chunk.id, cut.document_id, own_text(chunk))
            progress.step(len(some))
        self._save(project_id, rows, search.seen)
        terms = [it for it in rows if it.kind == EntryKind.TERM]
        return Counter("found" if search.seen[it.id].chunks else "not_found" for it in terms)

    def _save(
        self, project_id: str, rows: Sequence[MapEntryRow], seen: defaultdict[str, _Seen]
    ) -> None:
        table = MapEntryRow.__table__
        assert isinstance(table, sa.Table)
        # Somebody may have changed the name while the app was looking.
        query = (
            sa.update(table)
            .where(table.c.id == sa.bindparam("its_id"), table.c.folded == sa.bindparam("its_name"))
            .values(places=sa.bindparam("its_places"), rank=sa.bindparam("its_rank"))
        )
        with db.session() as session:
            for some in batched(rows, 500):
                session.execute(
                    query,
                    [
                        {
                            "its_id": it.id,
                            "its_name": it.folded,
                            "its_places": seen[it.id].chunks,
                            "its_rank": rank_of(it.id, it.confidence, seen[it.id].chunks),
                        }
                        for it in some
                    ],
                )
                without_source = [it.id for it in some if it.origin != EntryOrigin.MODEL]
                still = set(
                    session.scalars(sa.select(table.c.id).where(table.c.id.in_(without_source)))
                )
                session.execute(
                    sa.delete(MapPassageRow).where(MapPassageRow.entry_id.in_(without_source))
                )
                session.add_all(
                    passage_row(project_id, key, document_id, chunk_id, quote)
                    for key in without_source
                    if key in still
                    for document_id, (chunk_id, quote) in seen[key].passages.items()
                )
            _log(
                session,
                project_id,
                "curation.map_looked_up",
                {
                    "entry_count": len(rows),
                    "not_found_count": sum(
                        it.kind == EntryKind.TERM and not seen[it.id].chunks for it in rows
                    ),
                },
            )

    # ---- What the documents do not say any more ------------------------------------------

    def settle(self, project_id: str, document_id: str | None = None) -> int:
        """Find each passage again after its document was cut again or changed by hand.

        An entry that a model drafted goes back to a draft when one of its passages is gone, also
        when a person had confirmed it. Returns how many went back.
        """
        passage = MapPassageRow
        ours = sa.select(passage.id).where(passage.project_id == project_id)
        if document_id is not None:
            ours = ours.where(passage.document_id == document_id)
        with db.read_session() as session:
            if session.scalar(ours.limit(1)) is None:
                return 0
        if document_id is None:
            fresh = self._chunks.today(project_id).fresh
        else:
            cut = self._chunks.cut_in_use(project_id, document_id)
            fresh = {} if cut is None else {document_id: cut}
        with db.session() as session:
            lost: defaultdict[str, list[MapPassageRow]] = defaultdict(list)
            for it in _not_in_use(session, project_id, {cut.id for cut in fresh.values()}):
                if document_id in (None, it.document_id):
                    lost[it.document_id].append(it)
            gone: list[MapPassageRow] = []
            for some in batched(lost, ROUND):
                texts: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
                for cut, chunk in _chunks_of([fresh[key] for key in some if key in fresh]):
                    texts[cut.document_id].append((chunk.id, _plain(chunk.text)))
                for key in some:
                    for it in lost[key]:
                        quote = _plain(it.quote)
                        now = next((at for at, text in texts[key] if quote and quote in text), None)
                        if now is not None:
                            it.chunk_id, it.gone = now, False
                        elif not it.gone:
                            gone.append(it)
            return self._send_back(session, project_id, gone)

    def _send_back(self, session: Session, project_id: str, gone: Sequence[MapPassageRow]) -> int:
        if not gone:
            return 0
        entries = {row.id: row for row in _entries(session, {it.entry_id for it in gone})}
        hidden = self._read_with_older_rules(session, project_id, gone)
        back = 0
        for it in gone:
            entry = entries.get(it.entry_id)
            if entry is None or entry.origin != EntryOrigin.MODEL:
                # Here a passage only shows where the term stands. The next look finds others.
                session.delete(it)
                if entry is not None:
                    entry.places = None
                continue
            it.gone = True
            if it.id in hidden:
                it.quote = ""  # The rules of today may hide a part of it.
            if entry.state == EntryState.CONFIRMED:
                entry.state, entry.reason = EntryState.DRAFT, BackToDraft.PASSAGE_CHANGED
                back += 1
        _log(
            session,
            project_id,
            "curation.map_sent_back",
            {"passage_count": len(gone), "entry_count": back},
        )
        return back

    def _read_with_older_rules(
        self, session: Session, project_id: str, passages: Sequence[MapPassageRow]
    ) -> set[str]:
        now = self._screening.redaction_version(project_id)
        version: dict[str, str] = {}
        for some in batched({it.chunk_id for it in passages}, 500):
            found = session.execute(
                sa.select(ChunkRow.id, CutRow.redaction_version)
                .join(CutRow, CutRow.id == ChunkRow.cut_id)
                .where(ChunkRow.id.in_(some))
            )
            version |= {chunk_id: rules for chunk_id, rules in found}
        return {it.id for it in passages if version.get(it.chunk_id) != now}

    def forget(self, session: Session, project_id: str, document_id: str) -> int:
        """Delete what was made from a document whose time is over.

        An entry goes when a model drafted it from this document alone. With other passages it
        stays, and a person looks at it again.
        """
        passage = MapPassageRow
        ours = set(
            session.scalars(
                sa.select(passage.entry_id).where(
                    passage.project_id == project_id, passage.document_id == document_id
                )
            )
        )
        if not ours:
            return 0
        others: set[str] = set()
        for some in batched(ours, 500):
            others |= set(
                session.scalars(
                    sa.select(passage.entry_id).where(
                        passage.entry_id.in_(some), passage.document_id != document_id
                    )
                )
            )
        alone: set[str] = set()
        for entry in _entries(session, ours):
            entry.places = None
            if entry.origin != EntryOrigin.MODEL:
                continue
            if entry.id not in others:
                alone.add(entry.id)
            elif entry.state == EntryState.CONFIRMED:
                entry.state, entry.reason = EntryState.DRAFT, BackToDraft.PASSAGE_CHANGED
        session.flush()
        session.execute(sa.delete(passage).where(passage.document_id == document_id))
        return delete_entries(session, alone)


class _Search:
    """Reads one chunk after the other, and remembers what stands where."""

    def __init__(self, rows: Sequence[MapEntryRow]) -> None:
        self.seen: defaultdict[str, _Seen] = defaultdict(_Seen)
        terms = {it.id: it for it in rows if it.kind == EntryKind.TERM}
        names = [
            it
            for it in rows
            if it.kind == EntryKind.TERM or (it.kind == EntryKind.SYNONYM and it.term_id in terms)
        ]
        self._term_of = {it.id: it.term_id or it.id for it in names}
        self._finder = Finder((it.id, it.text) for it in names)
        self._source = {it.id for it in rows if it.origin == EntryOrigin.MODEL}
        self._links: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
        for it in rows:
            if it.kind == EntryKind.LINK and it.term_id in terms and it.target_id in terms:
                self._links[it.term_id].append((it.target_id, it.id))
        self._said = {it.id: it.definition for it in rows if it.definition}
        self._meaning = _meanings(names, terms, self._term_of)

    def read(self, chunk_id: str, document_id: str, text: str) -> None:
        of_name: defaultdict[str, list[Place]] = defaultdict(list)
        of_term: defaultdict[str, list[Place]] = defaultdict(list)
        chosen: dict[frozenset[str], set[str]] = {}
        at: defaultdict[tuple[int, int], list[Place]] = defaultdict(list)
        for place in self._finder.find(text):
            at[place.start, place.end].append(place)
        for same in at.values():
            terms = frozenset(self._term_of[it.key] for it in same)
            if terms not in chosen:
                chosen[terms] = set(choose_meaning(terms, text, self._meaning))
            for it in same:
                term_id = self._term_of[it.key]
                if term_id in chosen[terms]:
                    of_term[term_id].append(it)
                    if it.key != term_id:
                        of_name[it.key].append(it)
        for key, places in (*of_term.items(), *of_name.items()):
            if self._note(key, document_id):
                quote = best_sentence(text, places, split_sentences(text), self._said.get(key, ""))
                self.seen[key].passages[document_id] = (chunk_id, quote)
        for source_id, places in of_term.items():
            for target_id, link_id in self._links.get(source_id, ()):
                if target_id in of_term and self._note(link_id, document_id):
                    pair = nearest(places, of_term[target_id]) or ()
                    quote = sentences_with(text, pair, split_sentences(text))
                    self.seen[link_id].passages[document_id] = (chunk_id, quote)

    def _note(self, key: str, document_id: str) -> bool:
        """Count the chunk. Returns whether its passage should be kept too."""
        seen = self.seen[key]
        seen.chunks += 1
        return (
            key not in self._source
            and document_id not in seen.passages
            and len(seen.passages) < MOST_PASSAGES
        )


def _meanings(
    names: Iterable[MapEntryRow], terms: dict[str, MapEntryRow], term_of: dict[str, str]
) -> dict[str, Meaning]:
    """Only for terms that share a name with another one: the words that tell them apart."""
    of_name: defaultdict[str, set[str]] = defaultdict(set)
    for it in names:
        of_name[it.folded].add(term_of[it.id])
    shared = {key for keys in of_name.values() if len(keys) > 1 for key in keys}
    texts: defaultdict[str, list[str]] = defaultdict(list)
    with db.read_session() as session:
        for some in batched(shared, 500):
            for entry_id, quote in session.execute(
                sa.select(MapPassageRow.entry_id, MapPassageRow.quote).where(
                    MapPassageRow.entry_id.in_(some), ~MapPassageRow.gone
                )
            ):
                texts[entry_id].append(quote)
    return {key: Meaning.of([terms[key].definition, *texts[key]]) for key in shared}


def _chunks_of(cuts: Sequence[CutRow]) -> Iterator[tuple[CutRow, ChunkRow]]:
    """The chunks in use of these cuts, in the order of the text."""
    by_id = {cut.id: cut for cut in cuts}
    chunk = ChunkRow
    with db.read_session() as session:
        found = session.scalars(
            sa.select(chunk)
            .where(chunk.cut_id.in_(by_id), chunk.in_use)
            .order_by(chunk.cut_id, chunk.ordinal, chunk.part)
        ).all()
    return ((by_id[it.cut_id], it) for it in found)


def _not_in_use(session: Session, project_id: str, fresh: set[str]) -> list[MapPassageRow]:
    passage = MapPassageRow
    found = session.execute(
        sa.select(passage, ChunkRow.cut_id)
        .outerjoin(ChunkRow, sa.and_(ChunkRow.id == passage.chunk_id, ChunkRow.in_use))
        .where(passage.project_id == project_id)
    )
    # Also those that were gone before: a change by hand can be taken back.
    return [it for it, cut_id in found if it.gone or cut_id not in fresh]


def _entries(session: Session, ids: Collection[str]) -> Iterator[MapEntryRow]:
    for some in batched(ids, 500):
        yield from session.scalars(sa.select(MapEntryRow).where(MapEntryRow.id.in_(some)))


def _plain(text: str) -> str:
    return " ".join(text.split())


def _log(session: Session, project_id: str, action: str, details: dict[str, int]) -> None:
    registry.get(Security).audit.record(
        action,
        "concept_map",
        project_id,
        dict(details),
        project_id=project_id,
        actor=THE_APP,
        session=session,
    )

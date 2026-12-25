"""Puts a new draft of a model into the map, without touching what a person decided (CUR-9, CUR-10).

What is there already is found by its names. A rejected entry is not suggested again. An older draft that nobody
has decided on goes when the new one does not have it any more.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Sequence
from itertools import batched

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.core.ids import new_id

from .chunking.sentences import split_sentences
from .concept_map import (
    EntryOrigin,
    EntryState,
    delete_entries,
    folded,
    link_key,
    new_entry,
    rank_of,
)
from .concepts.draft import Draft, DraftEntry, DraftTerm, Passage
from .concepts.matching import (
    Finder,
    Meaning,
    Place,
    best_sentence,
    nearest,
    sentences_with,
)
from .concepts.terms import EntryKind, NameRole
from .models import MapEntryRow, MapPassageRow

MOST_PASSAGES = 5
"""So many passages of an entry are kept. The number of all of them stands next to it."""


def save_draft(session: Session, project_id: str, draft: Draft, source: str) -> Counter[str]:
    """Returns how many entries are new, and how many older ones went."""
    return _Merge(session, project_id, source).save(draft)


class _Merge:
    def __init__(self, session: Session, project_id: str, source: str) -> None:
        self._session = session
        self._project_id = project_id
        self._source = source
        row = MapEntryRow
        rows = session.scalars(sa.select(row).where(row.project_id == project_id)).all()
        self._rows = {it.id: it for it in rows}
        self._terms_named: defaultdict[str, list[str]] = defaultdict(list)
        self._names: defaultdict[str, dict[str, MapEntryRow]] = defaultdict(dict)
        self._links: dict[tuple[str | None, ...], MapEntryRow] = {}
        for it in rows:
            if it.kind == EntryKind.LINK:
                self._links[link_key(it)] = it
                continue
            term_id = it.id if it.kind == EntryKind.TERM else it.term_id
            if term_id is None:
                continue
            self._names[term_id][it.folded] = it
            # "This is no other name of that term" says that the name stands for something else.
            if it.kind == EntryKind.TERM or it.state != EntryState.REJECTED:
                self._terms_named[it.folded].append(term_id)
        self._found: set[str] = set()
        self._passages: dict[str, list[tuple[Passage, str]]] = {}
        self._counts: Counter[str] = Counter()

    def save(self, draft: Draft) -> Counter[str]:
        by_name: defaultdict[str, list[int]] = defaultdict(list)
        for number, term in enumerate(draft.terms):
            by_name[folded(term.label)].append(number)
        there: dict[int, str | None] = {}
        for name, numbers in by_name.items():
            there |= self._match(name, [(number, draft.terms[number]) for number in numbers])
        for number, term in enumerate(draft.terms):
            row = self._rows.get(there[number] or "")
            if row is not None and row.state == EntryState.REJECTED:
                there[number] = None
                continue
            there[number] = self._term(row, term)
        for link in draft.links:
            source_id, target_id = there[link.source], there[link.target]
            if source_id is None or target_id is None or source_id == target_id:
                continue
            row = new_entry(self._project_id, EntryKind.LINK, EntryOrigin.MODEL, self._source)
            row.term_id, row.link_kind, row.target_id = source_id, link.kind, target_id
            ends = [_names_of(draft.terms[link.source]), _names_of(draft.terms[link.target])]
            known = self._links.get(link_key(row))
            self._links.setdefault(link_key(row), row)
            self._put(known, row, link, ends)
        if draft.terms:  # an empty answer is no reason to throw a draft away
            self._drop_older()
        self._session.flush()
        self._write_passages()
        return self._counts

    def _match(self, name: str, drafted: Sequence[tuple[int, DraftTerm]]) -> dict[int, str | None]:
        """Which term of the map each of these is. All of them have the same name."""
        known = list(dict.fromkeys(self._terms_named.get(name, ())))
        if not known:
            # The model may call the main name what a person calls the other one.
            for _, term in drafted[:1]:
                others = (self._terms_named.get(folded(it), ()) for it in term.synonyms)
                known = [
                    it
                    for it in dict.fromkeys(term_id for some in others for term_id in some)
                    if self._rows[it].state != EntryState.REJECTED
                ][:1]
        words = {
            key: set(Meaning.of([self._rows[key].definition]).words)
            for key in known
            if key in self._rows
        }
        best = sorted(
            (
                (-len(words[key] & Meaning.of([term.meaning]).words.keys()), place, number)
                for number, term in drafted
                for place, key in enumerate(known)
                if key in words
            ),
        )
        found: dict[int, str | None] = {number: None for number, _ in drafted}
        used: set[int] = set()
        for _, place, number in best:
            if found[number] is None and place not in used:
                found[number] = known[place]
                used.add(place)
        return found

    def _term(self, known: MapEntryRow | None, term: DraftTerm) -> str:
        row = new_entry(self._project_id, EntryKind.TERM, EntryOrigin.MODEL, self._source)
        row.text, row.folded, row.definition = term.label, folded(term.label), term.meaning
        row = self._put(known, row, term, [_names_of(term)])
        names = self._names[row.id]
        names.setdefault(row.folded, row)
        others = dict(term.synonyms)
        if folded(term.label) not in names:
            others[term.label] = DraftEntry(term.passages, term.asked)
        for text, entry in others.items():
            other = new_entry(self._project_id, EntryKind.SYNONYM, EntryOrigin.MODEL, self._source)
            other.term_id, other.text, other.folded = row.id, text, folded(text)
            other.role = NameRole.SYNONYM
            there = names.get(other.folded)
            if there is row:
                continue
            names.setdefault(other.folded, other)
            self._put(there, other, entry, [[text], [row.text, term.label]])
        return row.id

    def _put(
        self,
        known: MapEntryRow | None,
        new: MapEntryRow,
        entry: DraftEntry,
        names: Sequence[Sequence[str]],
    ) -> MapEntryRow:
        """Add the entry, or bring an undecided one up to date. Returns the one in the map."""
        if known is None:
            row = new
            self._session.add(row)
            self._rows[row.id] = row
            self._counts["new"] += 1
        else:
            row = known
            self._found.add(row.id)
            if row.state != EntryState.DRAFT or row.origin != EntryOrigin.MODEL:
                return row
            row.source_name = self._source
            if row.reason is None:
                row.definition = new.definition
        self._found.add(row.id)
        row.confidence = round(entry.confidence, 4)
        row.found, row.asked = len(entry.passages), max(entry.asked, len(entry.passages))
        row.rank = rank_of(row.id, row.confidence, row.places)
        self._passages[row.id] = [
            (it, _quote(it.text, names, new.definition))
            for it in _spread(entry.passages, MOST_PASSAGES)
        ]
        return row

    def _drop_older(self) -> None:
        older = {
            row.id
            for row in self._rows.values()
            if row.id not in self._found
            and row.state == EntryState.DRAFT
            and row.origin == EntryOrigin.MODEL
            and row.reason is None
        }
        # A term stays while something hangs on it that stays.
        needed = {
            key
            for row in self._rows.values()
            if row.id not in older
            for key in (row.term_id, row.target_id)
        }
        older -= {key for key in needed if key is not None}
        delete_entries(self._session, older)
        self._counts["gone"] = len(older)

    def _write_passages(self) -> None:
        for some in batched(self._passages, 500):
            self._session.execute(sa.delete(MapPassageRow).where(MapPassageRow.entry_id.in_(some)))
        self._session.add_all(
            passage_row(self._project_id, entry_id, it.document_id, it.chunk_id, quote)
            for entry_id, found in self._passages.items()
            for it, quote in found
        )


def passage_row(
    project_id: str, entry_id: str, document_id: str, chunk_id: str, quote: str
) -> MapPassageRow:
    return MapPassageRow(
        id=new_id(),
        project_id=project_id,
        entry_id=entry_id,
        document_id=document_id,
        chunk_id=chunk_id,
        quote=quote,
        gone=False,
    )


def _names_of(term: DraftTerm) -> list[str]:
    return [term.label, *term.synonyms]


def _spread(passages: Iterable[Passage], most: int) -> list[Passage]:
    """Passages of different documents say more than several of the same one."""
    first: dict[str, Passage] = {}
    rest: list[Passage] = []
    for it in passages:
        if it.document_id in first:
            rest.append(it)
        else:
            first[it.document_id] = it
    return [*first.values(), *rest][:most]


def _quote(text: str, names: Sequence[Collection[str]], meaning: str) -> str:
    """The sentence that says what the term is, or the sentences with both ends of the link."""
    finder = Finder((str(place), name) for place, group in enumerate(names) for name in group)
    places: defaultdict[str, list[Place]] = defaultdict(list)
    for it in finder.find(text):
        places[it.key].append(it)
    sentences = split_sentences(text)
    if len(names) == 1:
        return best_sentence(text, places["0"], sentences, meaning) or text
    return sentences_with(text, nearest(places["0"], places["1"]) or (), sentences) or text

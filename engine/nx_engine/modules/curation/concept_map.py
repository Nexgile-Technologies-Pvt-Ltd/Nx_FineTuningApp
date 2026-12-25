"""The concept map of a project: what it holds, and what a person decides about it (CUR-9, CUR-10, CUR-12).

A model drafts entries (`map_runs.py`), a file brings them, or a person adds them. Nobody but a person confirms
one. Everything else in the app sees only `confirmed`, so a draft never has an effect.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import batched

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.curation import ConceptLink, ConceptLinkKind, ConceptMap, ConceptTerm
from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from .chunks import Chunks
from .concepts.files import MapFormat, write_file
from .concepts.loops import Link, find_loops, loop_with
from .concepts.terms import (
    OWN,
    EntryKind,
    FileLink,
    FileMap,
    FileTerm,
    LinkKind,
    Name,
    NameRole,
    fold,
)
from .models import ChunkRow, MapConflictRow, MapEntryRow, MapNeedRow, MapPassageRow

LONGEST_NAME = 200
LONGEST_DEFINITION = 4000
NO_CONFIDENCE = {True: 1.0, False: 2.0}
"""Where entries without a number stand in the list: found in the documents, and not found."""


class EntryState(StrEnum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class EntryOrigin(StrEnum):
    MODEL = "model"
    FILE = "file"
    PERSON = "person"


class BackToDraft(StrEnum):
    """Why nobody can use an entry any more that a person had confirmed."""

    PASSAGE_CHANGED = "passage_changed"
    """A passage that it comes from is not in the documents any more, or says something else."""
    FILE_CHANGED = "file_changed"
    """A newer file has another name or another definition."""


class Found(StrEnum):
    YES = "yes"
    NO = "no"
    NOT_LOOKED = "not_looked"


class MapEntryError(InvalidError):
    code = "curation.map_entry_not_valid"


class LoopError(ConflictError):
    code = "curation.map_loop"


@dataclass(frozen=True, slots=True)
class EntryFilter:
    kinds: tuple[EntryKind, ...] = ()
    states: tuple[EntryState, ...] = ()
    origin: EntryOrigin | None = None
    found: Found | None = None
    changed: bool = False
    """Only what went back to a draft."""
    text: str = ""
    term_id: str | None = None
    """This term, with its other names and its links."""


@dataclass(frozen=True, slots=True)
class Entry:
    """An entry with what is needed to read it."""

    row: MapEntryRow
    term: MapEntryRow | None
    target: MapEntryRow | None
    same_name: bool = False
    """Another term has this name too, with another meaning."""


@dataclass(frozen=True, slots=True)
class Decided:
    changed: int
    in_loop: int
    """Links that were left as they are, because they go round in a circle."""


@dataclass(frozen=True, slots=True)
class MapCounts:
    states: Mapping[tuple[EntryKind, EntryState], int] = field(default_factory=dict)
    not_found: int = 0
    """Terms that no chunk has. Rejected ones do not count."""
    changed: int = 0
    not_looked: int = 0


class ConceptMaps:
    def __init__(self, chunks: Chunks) -> None:
        self._chunks = chunks

    # ---- What the rest of the app may use ------------------------------------------------

    def confirmed(self, project_id: str) -> ConceptMap:
        """See `contracts/curation.py`. An entry counts only while all of its passages are in use."""
        row = MapEntryRow
        with db.read_session() as session:
            rows = session.scalars(
                sa.select(row)
                .where(row.project_id == project_id, row.state == EntryState.CONFIRMED)
                .order_by(row.id)
            ).all()
        places, out = self._passages_now(project_id)
        # A term from a file or a person holds without its passages. What a model read there does not.
        rows = [it for it in rows if it.origin != EntryOrigin.MODEL or it.id not in out]
        terms = {it.id: it for it in rows if it.kind == EntryKind.TERM}
        names: defaultdict[str, list[str]] = defaultdict(list)
        for it in rows:
            if it.kind == EntryKind.SYNONYM and it.term_id in terms:
                names[it.term_id].append(it.text)
        return ConceptMap(
            project_id=project_id,
            terms=tuple(
                ConceptTerm(
                    it.id,
                    it.text,
                    tuple(names[it.id]),
                    it.definition,
                    it.identifier,
                    tuple(places[it.id]),
                )
                for it in terms.values()
            ),
            links=tuple(
                ConceptLink(it.term_id, ConceptLinkKind(it.link_kind), it.target_id)
                for it in rows
                if it.kind == EntryKind.LINK
                and it.term_id in terms
                and it.target_id in terms
                and it.link_kind is not None
            ),
        )

    def _passages_now(self, project_id: str) -> tuple[defaultdict[str, list[str]], set[str]]:
        """The chunks of each entry that may be used now, and the entries that lost one.

        It looks at the chunks themselves, so it is right also before `settle` has run.
        """
        fresh = {cut.id for cut in self._chunks.today(project_id).fresh.values()}
        passage = MapPassageRow
        places: defaultdict[str, list[str]] = defaultdict(list)
        out: set[str] = set()
        with db.read_session() as session:
            found = session.execute(
                sa.select(passage.entry_id, passage.chunk_id, passage.gone, ChunkRow.cut_id)
                .outerjoin(ChunkRow, sa.and_(ChunkRow.id == passage.chunk_id, ChunkRow.in_use))
                .where(passage.project_id == project_id)
                .order_by(passage.id)
            )
            for entry_id, chunk_id, gone, cut_id in found:
                if gone or cut_id not in fresh:
                    out.add(entry_id)
                else:
                    places[entry_id].append(chunk_id)
        return places, out

    # ---- Read ----------------------------------------------------------------------------

    def counts(self, project_id: str) -> MapCounts:
        row = MapEntryRow
        alive = (row.project_id == project_id, row.state != EntryState.REJECTED)
        with db.read_session() as session:
            states = session.execute(
                sa.select(row.kind, row.state, sa.func.count())
                .where(row.project_id == project_id)
                .group_by(row.kind, row.state)
            ).all()

            def count(*which: sa.ColumnElement[bool]) -> int:
                query = sa.select(sa.func.count()).select_from(row).where(*alive, *which)
                return session.scalar(query) or 0

            return MapCounts(
                {(EntryKind(kind), EntryState(state)): n for kind, state, n in states},
                not_found=count(row.kind == EntryKind.TERM, row.places == 0),
                changed=count(row.reason.is_not(None)),
                not_looked=count(row.places.is_(None)),
            )

    def page_of(self, project_id: str, filter: EntryFilter, page: PageRequest) -> Page[Entry]:
        """The entries, the least certain first."""
        with db.read_session() as session:
            found = db.paginate(session, _matching(project_id, filter), page, key=MapEntryRow.rank)
            return Page(items=_with_terms(session, found.items), next_cursor=found.next_cursor)

    def entry(self, project_id: str, entry_id: str) -> tuple[Entry, list[MapPassageRow]]:
        with db.read_session() as session:
            row = _get(session, project_id, entry_id)
            passages = session.scalars(
                sa.select(MapPassageRow)
                .where(MapPassageRow.entry_id == entry_id)
                .order_by(MapPassageRow.id)
            ).all()
            return _with_terms(session, [row])[0], list(passages)

    def around(self, project_id: str, term_id: str) -> list[Entry]:
        """The other names and the links of a term. Rejected ones are left out."""
        row = MapEntryRow
        with db.read_session() as session:
            rows = session.scalars(
                sa.select(row)
                .where(
                    row.project_id == project_id,
                    row.state != EntryState.REJECTED,
                    sa.or_(row.term_id == term_id, row.target_id == term_id),
                )
                .order_by(row.kind.desc(), row.id)
            ).all()
            return _with_terms(session, rows)

    def loops(self, project_id: str) -> list[list[Entry]]:
        """Links that go round in a circle. A person has to reject one of each."""
        with db.read_session() as session:
            links = _links(session, project_id)
            found = find_loops(links.values())
            wanted = [link.id for loop in found for link in loop]
            rows = {row.id: row for row in _by_id(session, wanted)}
            entries = {it.row.id: it for it in _with_terms(session, list(rows.values()))}
        return [[entries[link.id] for link in loop] for loop in found]

    # ---- Decide --------------------------------------------------------------------------

    def decide(self, project_id: str, entry_ids: Sequence[str], state: EntryState) -> Decided:
        with db.session() as session:
            rows = [row for row in _by_id(session, entry_ids) if row.project_id == project_id]
            if len(rows) < len(set(entry_ids)):
                raise _not_found()
            return self._decide(session, project_id, rows, state)

    def decide_all(self, project_id: str, filter: EntryFilter, state: EntryState) -> Decided:
        """Everything that the filter shows. For a file with thousands of terms that somebody knows."""
        with db.session() as session:
            rows = list(session.scalars(_matching(project_id, filter)))
            return self._decide(session, project_id, rows, state)

    def _decide(
        self, session: Session, project_id: str, rows: Sequence[MapEntryRow], state: EntryState
    ) -> Decided:
        in_loop: set[str] = set()
        if state is EntryState.CONFIRMED:
            links = _links(session, project_id)
            links |= {row.id: _link(row) for row in rows if row.kind == EntryKind.LINK}
            loops = find_loops(links.values())
            in_loop = {link.id for loop in loops for link in loop} & {row.id for row in rows}
            if in_loop and len(rows) == 1:
                raise _loop()
        now, actor = utc_now(), _actor()
        changed = [row for row in rows if row.id not in in_loop and row.state != state]
        for row in changed:
            row.state, row.reason = state, None
            row.decided_by, row.decided_at = actor, now
        # What was gone from the documents was seen now, so it does not come up again.
        if state is EntryState.CONFIRMED:
            for some in batched((row.id for row in changed), 500):
                session.execute(
                    sa.delete(MapPassageRow).where(
                        MapPassageRow.entry_id.in_(some), MapPassageRow.gone
                    )
                )
        if changed:
            kinds = Counter(row.kind for row in changed)
            _log(
                session,
                "curation.map_decided",
                project_id,
                {"state": state, **{f"{kind}_count": n for kind, n in sorted(kinds.items())}},
            )
        return Decided(len(changed), len(in_loop))

    # ---- Change by hand ------------------------------------------------------------------

    def add_term(self, project_id: str, text: str, definition: str = "") -> str:
        """A new term. The same name may be there already, when it means something else."""
        with db.session() as session:
            row = _by_person(project_id, EntryKind.TERM, text=_name(text), definition=definition)
            _definition(row, definition)
            session.add(row)
            _log(session, "curation.map_entry_added", project_id, {"kind": row.kind}, row.id)
            return row.id

    def add_synonym(self, project_id: str, term_id: str, text: str) -> str:
        with db.session() as session:
            term = _get(session, project_id, term_id, EntryKind.TERM)
            row = _by_person(project_id, EntryKind.SYNONYM, text=_name(text), term_id=term.id)
            row.role = NameRole.SYNONYM
            same = [term, *_of_term(session, term.id, EntryKind.SYNONYM)]
            there = next((it for it in same if it.folded == row.folded), None)
            if there is not None:
                if there.state != EntryState.REJECTED:
                    raise MapEntryError(
                        "The term has this name already.", next_step="Type another name."
                    )
                # Somebody rejected it before, and wants it now.
                self._decide(session, project_id, [there], EntryState.CONFIRMED)
                return there.id
            session.add(row)
            _log(session, "curation.map_entry_added", project_id, {"kind": row.kind}, row.id)
            return row.id

    def add_link(self, project_id: str, source_id: str, kind: LinkKind, target_id: str) -> str:
        with db.session() as session:
            source = _get(session, project_id, source_id, EntryKind.TERM)
            target = _get(session, project_id, target_id, EntryKind.TERM)
            row = _by_person(project_id, EntryKind.LINK, term_id=source.id, target_id=target.id)
            row.link_kind = kind
            _refuse_link(session, project_id, row)
            for there in _of_term(session, source.id, EntryKind.LINK):
                if link_key(there) == link_key(row):  # somebody rejected it before
                    self._decide(session, project_id, [there], EntryState.CONFIRMED)
                    return there.id
            session.add(row)
            _log(session, "curation.map_entry_added", project_id, {"kind": row.kind}, row.id)
            return row.id

    def change(
        self,
        project_id: str,
        entry_id: str,
        *,
        text: str | None = None,
        definition: str | None = None,
        link_kind: LinkKind | None = None,
        turn: bool = False,
    ) -> None:
        """Correct an entry. That also confirms it, because a person says what is right."""
        with db.session() as session:
            row = _get(session, project_id, entry_id)
            if row.kind == EntryKind.LINK:
                if turn:
                    row.term_id, row.target_id = row.target_id, row.term_id
                row.link_kind = link_kind or row.link_kind
                _refuse_link(session, project_id, row)
            else:
                if text is not None:
                    row.text = _name(text)
                    row.folded = folded(row.text)
                    row.places = None
                if definition is not None and row.kind == EntryKind.TERM:
                    _definition(row, definition)
            row.state, row.reason = EntryState.CONFIRMED, None
            row.decided_by, row.decided_at = _actor(), utc_now()
            _log(session, "curation.map_entry_changed", project_id, {"kind": row.kind}, row.id)

    def merge(self, project_id: str, term_id: str, into_id: str) -> None:
        """Two terms are the same thing: the first becomes another name of the second."""
        if term_id == into_id:
            raise MapEntryError("This is the same term.", next_step="Choose another term.")
        with db.session() as session:
            term = _get(session, project_id, term_id, EntryKind.TERM)
            into = _get(session, project_id, into_id, EntryKind.TERM)
            names = {into.folded} | {
                it.folded for it in _of_term(session, into.id, EntryKind.SYNONYM)
            }
            links = {link_key(it): it for it in _of_term(session, into.id, EntryKind.LINK)}
            for row in _of_term(session, term.id):
                if row.kind == EntryKind.SYNONYM:
                    if row.folded in names:
                        delete_entries(session, [row.id])
                    else:
                        row.term_id = into.id
                        names.add(row.folded)
                    continue
                row.term_id = into.id if row.term_id == term.id else row.term_id
                row.target_id = into.id if row.target_id == term.id else row.target_id
                if row.term_id == row.target_id or link_key(row) in links:
                    delete_entries(session, [row.id])
                else:
                    links[link_key(row)] = row
            session.execute(sa.delete(MapNeedRow).where(MapNeedRow.term_id == term.id))
            session.execute(
                sa.update(MapConflictRow)
                .where(MapConflictRow.term_id == term.id)
                .values(term_id=into.id)
            )
            into.definition = into.definition or term.definition
            into.places = None
            if term.folded in names:
                # The same word: only its passages are worth keeping.
                session.execute(
                    sa.update(MapPassageRow)
                    .where(MapPassageRow.entry_id == term.id)
                    .values(entry_id=into.id)
                )
                session.delete(term)
            else:
                term.kind, term.term_id, term.role = EntryKind.SYNONYM, into.id, NameRole.SYNONYM
                term.state, term.reason = EntryState.CONFIRMED, None
                term.decided_by, term.decided_at = _actor(), utc_now()
            _log(session, "curation.map_terms_merged", project_id, {"into_id": into.id}, term_id)

    # ---- Files ---------------------------------------------------------------------------

    def export(self, project_id: str, to: MapFormat, *, only_confirmed: bool) -> bytes:
        """The map as a file, with the identifiers that it came with."""
        row = MapEntryRow
        wanted = (
            [EntryState.CONFIRMED] if only_confirmed else [EntryState.CONFIRMED, EntryState.DRAFT]
        )
        with db.session() as session:
            rows = session.scalars(
                sa.select(row)
                .where(row.project_id == project_id, row.state.in_(wanted))
                .order_by(row.id)
            ).all()
            content, states = to_file(rows)
            _log(
                session,
                "curation.map_exported",
                project_id,
                {"format": to, "term_count": len(content.terms)},
            )
        return write_file(content, to, notes=states)


def to_file(rows: Iterable[MapEntryRow]) -> tuple[FileMap, dict[int, str]]:
    rows = list(rows)
    terms = [row for row in rows if row.kind == EntryKind.TERM]
    place = {row.id: number for number, row in enumerate(terms)}
    names: defaultdict[str, list[Name]] = defaultdict(list)
    links = []
    for row in rows:
        if row.term_id not in place:
            continue
        if row.kind == EntryKind.SYNONYM:
            role = NameRole(row.role or NameRole.SYNONYM)
            names[row.term_id].append(Name(row.text, row.language, role))
        elif row.target_id in place and row.link_kind is not None:
            links.append(
                FileLink(place[row.term_id], LinkKind(row.link_kind), place[row.target_id])
            )
    content = FileMap(
        tuple(
            FileTerm(
                label=row.text,
                identifier=row.identifier or f"{OWN}{row.id}",
                language=row.language,
                definition=row.definition,
                names=tuple(names[row.id]),
            )
            for row in terms
        ),
        tuple(links),
    )
    return content, {number: row.state for number, row in enumerate(terms)}


def folded(text: str) -> str:
    return " ".join(fold(text))


def rank_of(entry_id: str, confidence: float | None, places: int | None) -> str:
    value = NO_CONFIDENCE[places != 0] if confidence is None else confidence
    return f"{value:.4f}-{entry_id}"


def new_entry(project_id: str, kind: EntryKind, origin: EntryOrigin, source: str) -> MapEntryRow:
    entry_id = new_id()
    return MapEntryRow(
        id=entry_id,
        project_id=project_id,
        kind=kind,
        term_id=None,
        link_kind=None,
        target_id=None,
        text="",
        folded="",
        language=None,
        role=None,
        definition="",
        identifier=None,
        file_digest=None,
        origin=origin,
        source_name=source,
        state=EntryState.DRAFT,
        reason=None,
        confidence=None,
        found=0,
        asked=0,
        places=None,
        rank=rank_of(entry_id, None, None),
        made_at=utc_now(),
        decided_by=None,
        decided_at=None,
    )


def _by_person(
    project_id: str,
    kind: EntryKind,
    *,
    text: str = "",
    definition: str = "",
    term_id: str | None = None,
    target_id: str | None = None,
) -> MapEntryRow:
    actor = _actor()
    row = new_entry(project_id, kind, EntryOrigin.PERSON, actor)
    row.text, row.folded, row.definition = text, folded(text), definition.strip()
    row.term_id, row.target_id = term_id, target_id
    row.state, row.decided_by, row.decided_at = EntryState.CONFIRMED, actor, utc_now()
    return row


def _name(text: str) -> str:
    text = " ".join(text.split())
    if not fold(text) or len(text) > LONGEST_NAME:
        raise MapEntryError(
            f"A name needs at least one letter, and at most {LONGEST_NAME} characters.",
            next_step="Type the name as it stands in your documents.",
        )
    return text


def _definition(row: MapEntryRow, text: str) -> None:
    if len(text) > LONGEST_DEFINITION:
        raise MapEntryError(
            f"The definition is longer than {LONGEST_DEFINITION:,} characters.",
            next_step="Say it in a few sentences.",
        )
    row.definition = text.strip()


def _matching(project_id: str, filter: EntryFilter) -> sa.Select[MapEntryRow]:
    row = MapEntryRow
    query = sa.select(row).where(row.project_id == project_id)
    if filter.kinds:
        query = query.where(row.kind.in_(filter.kinds))
    if filter.states:
        query = query.where(row.state.in_(filter.states))
    if filter.origin is not None:
        query = query.where(row.origin == filter.origin)
    if filter.found is Found.YES:
        query = query.where(row.places > 0)
    elif filter.found is Found.NO:
        query = query.where(row.places == 0)
    elif filter.found is Found.NOT_LOOKED:
        query = query.where(row.places.is_(None))
    if filter.changed:
        query = query.where(row.reason.is_not(None))
    if filter.term_id is not None:
        query = query.where(
            sa.or_(
                row.id == filter.term_id,
                row.term_id == filter.term_id,
                row.target_id == filter.term_id,
            )
        )
    if words := folded(filter.text):
        terms = sa.select(row.id).where(
            row.project_id == project_id, row.folded.contains(words, autoescape=True)
        )
        query = query.where(
            sa.or_(row.id.in_(terms), row.term_id.in_(terms), row.target_id.in_(terms))
        )
    return query


def _with_terms(session: Session, rows: Sequence[MapEntryRow]) -> list[Entry]:
    ids = {key for row in rows for key in (row.term_id, row.target_id) if key is not None}
    terms = {row.id: row for row in _by_id(session, ids)}
    names = {row.folded for row in rows if row.kind == EntryKind.TERM}
    many: set[str] = set()
    for some in batched(names, 500):
        row = MapEntryRow
        many |= set(
            session.scalars(
                sa.select(row.folded)
                .where(
                    row.project_id == rows[0].project_id,
                    row.kind == EntryKind.TERM,
                    row.state != EntryState.REJECTED,
                    row.folded.in_(some),
                )
                .group_by(row.folded)
                .having(sa.func.count() > 1)
            )
        )
    return [
        Entry(
            row,
            terms.get(row.term_id or ""),
            terms.get(row.target_id or ""),
            row.kind == EntryKind.TERM and row.folded in many,
        )
        for row in rows
    ]


def _by_id(session: Session, ids: Iterable[str]) -> list[MapEntryRow]:
    found: list[MapEntryRow] = []
    for some in batched(dict.fromkeys(ids), 500):
        found += session.scalars(sa.select(MapEntryRow).where(MapEntryRow.id.in_(some)))
    return found


def _get(
    session: Session, project_id: str, entry_id: str, kind: EntryKind | None = None
) -> MapEntryRow:
    row = session.get(MapEntryRow, entry_id)
    if row is None or row.project_id != project_id or (kind is not None and row.kind != kind):
        raise _not_found()
    return row


def _of_term(session: Session, term_id: str, kind: EntryKind | None = None) -> list[MapEntryRow]:
    row = MapEntryRow
    query = sa.select(row).where(sa.or_(row.term_id == term_id, row.target_id == term_id))
    if kind is not None:
        query = query.where(row.kind == kind)
    return list(session.scalars(query.order_by(row.id)))


def link_key(row: MapEntryRow) -> tuple[str | None, ...]:
    ends = (row.term_id, row.target_id)
    if row.link_kind == LinkKind.RELATED:
        ends = (min(ends, key=str), max(ends, key=str))
    return (row.link_kind, *ends)


def _links(session: Session, project_id: str) -> dict[str, Link]:
    """The links that count: not rejected, and between terms that are not rejected."""
    row = MapEntryRow
    rejected = sa.select(row.id).where(
        row.project_id == project_id,
        row.kind == EntryKind.TERM,
        row.state == EntryState.REJECTED,
    )
    found = session.execute(
        sa.select(row.id, row.term_id, row.link_kind, row.target_id).where(
            row.project_id == project_id,
            row.kind == EntryKind.LINK,
            row.state != EntryState.REJECTED,
            row.term_id.not_in(rejected),
            row.target_id.not_in(rejected),
        )
    )
    return {
        key: Link(key, source or "", LinkKind(kind or ""), target or "")
        for key, source, kind, target in found
    }


def _link(row: MapEntryRow) -> Link:
    return Link(row.id, row.term_id or "", LinkKind(row.link_kind or ""), row.target_id or "")


def _refuse_link(session: Session, project_id: str, row: MapEntryRow) -> None:
    """Refuse what a person says when it cannot be right, or is there already."""
    if row.term_id == row.target_id:
        raise MapEntryError(
            "A term cannot have a link to itself.", next_step="Choose another term."
        )
    same = [it for it in _of_term(session, row.term_id or "", EntryKind.LINK) if it.id != row.id]
    if any(link_key(it) == link_key(row) and it.state != EntryState.REJECTED for it in same):
        raise MapEntryError("This link is there already.", next_step="Choose another one.")
    if loop_with(_link(row), _links(session, project_id).values()) is not None:
        raise _loop()


def delete_entries(session: Session, ids: Iterable[str]) -> int:
    """Delete entries, and what hangs on a term that goes. Returns how many went."""
    wanted = set(ids)
    row = MapEntryRow
    for some in batched(tuple(wanted), 500):
        wanted |= set(
            session.scalars(
                sa.select(row.id).where(sa.or_(row.term_id.in_(some), row.target_id.in_(some)))
            )
        )
    for some in batched(wanted, 500):
        session.execute(sa.delete(MapPassageRow).where(MapPassageRow.entry_id.in_(some)))
        session.execute(sa.delete(MapNeedRow).where(MapNeedRow.term_id.in_(some)))
        session.execute(sa.delete(MapConflictRow).where(MapConflictRow.term_id.in_(some)))
        session.execute(sa.delete(row).where(row.id.in_(some)))
    return len(wanted)


def _loop() -> LoopError:
    return LoopError(
        "This link goes round in a circle with others, such as A is part of B, and B is part of A.",
        next_step="Look at the errors to solve, and reject the link that is wrong.",
    )


def _not_found() -> NotFoundError:
    return NotFoundError(
        "This entry is not in the map any more.",
        next_step="Load the list again.",
        code="curation.map_entry_not_found",
    )


def _actor() -> str:
    return registry.get(Security).identity.current().name


def _log(
    session: Session,
    action: str,
    project_id: str,
    details: Mapping[str, str | int],
    entry_id: str | None = None,
) -> None:
    registry.get(Security).audit.record(
        action,
        "concept_map" if entry_id is None else "concept_map_entry",
        entry_id or project_id,
        dict(details),
        project_id=project_id,
        session=session,
    )

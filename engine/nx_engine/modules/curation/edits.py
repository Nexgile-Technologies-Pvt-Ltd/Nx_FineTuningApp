"""What a person may do to chunks: split, join, change, drop, and take it back (CUR-8).

`by_hand/replay.py` says how the changes are kept when a document is cut again.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import batched

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from .by_hand.replay import (
    ChunkEditKind,
    ChunkEditState,
    Tools,
    own_text,
    replay,
    words_of,
)
from .chunking.cut import MAX_SIZE
from .chunking.sentences import split_sentences
from .chunking.tokens import estimate_tokens
from .chunks import Chunks, chunk_of
from .copies.difference import Segment, changes
from .map_look import MapLook
from .models import ChunkEditRow, ChunkRow, ChunkSetRow, CutRow
from .privacy.types import TITLES
from .screening import Screening


class ChunkNotInUseError(ConflictError):
    code = "curation.chunk_not_in_use"

    def __init__(self) -> None:
        super().__init__(
            "This chunk is not in use any more, so nothing was changed.",
            next_step="Load the list again, and change the chunk that is in its place now.",
        )


class LaterChangeError(ConflictError):
    code = "curation.later_change"

    def __init__(self) -> None:
        super().__init__(
            "Somebody changed the result of this change later.",
            next_step="Undo the later change first.",
        )


class ChunkEditNotValidError(InvalidError):
    code = "curation.chunk_edit_not_valid"


@dataclass(frozen=True, slots=True)
class ChunkEdit:
    """A change, with what stood there before and what a person made of it."""

    row: ChunkEditRow
    document_name: str
    before: tuple[str, ...]
    after: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Beside:
    """An edited chunk next to the chunks of the app that it was made from."""

    originals: tuple[Chunk, ...]
    changes: tuple[Segment, ...]
    edit: ChunkEditRow


class ChunkEdits:
    def __init__(self, screening: Screening, chunks: Chunks, concepts: MapLook) -> None:
        self._screening = screening
        self._chunks = chunks
        self._concepts = concepts

    # ---- Change and take back ------------------------------------------------------------

    def split(self, project_id: str, chunk_id: str, at: int) -> list[Chunk]:
        """Two chunks from one. `at` counts in the text after what repeats the chunk before."""
        row, _ = self._usable(project_id, [chunk_id])
        text = own_text(row[0])
        parts = [text[:at].rstrip(), text[at:].lstrip()] if 0 < at < len(text) else []
        if not all(parts) or not parts:
            raise ChunkEditNotValidError(
                "One of the two parts would be empty.",
                next_step="Choose a place inside the text.",
            )
        return self._make(project_id, ChunkEditKind.SPLIT, [chunk_id], parts)

    def join(self, project_id: str, chunk_ids: Sequence[str]) -> list[Chunk]:
        """One chunk from neighbours in the same document."""
        rows, cut = self._usable(project_id, chunk_ids)
        if len(rows) < 2:
            raise ChunkEditNotValidError(
                "There is nothing to join.", next_step="Choose two chunks that stand side by side."
            )
        with db.read_session() as session:
            order = [row.id for row in _in_use(session, cut.id)]
        first = order.index(rows[0].id)
        if order[first : first + len(rows)] != [row.id for row in rows]:
            raise ChunkEditNotValidError(
                "These chunks do not stand side by side.",
                next_step="Join a chunk with the one after it.",
            )
        _refuse_size("\n\n".join(own_text(row) for row in rows))
        return self._make(project_id, ChunkEditKind.JOIN, chunk_ids, [])

    def change(self, project_id: str, chunk_id: str, text: str) -> list[Chunk]:
        """Another text for a chunk. What repeats the chunk before stays as it is."""
        rows, _ = self._usable(project_id, [chunk_id])
        return self._make(
            project_id, ChunkEditKind.CHANGE, [chunk_id], [self._typed(project_id, rows[0], text)]
        )

    def drop(self, project_id: str, chunk_ids: Sequence[str]) -> None:
        """Do not use these chunks of one document. Each one is a change that can be taken back."""
        self._make(project_id, ChunkEditKind.DROP, chunk_ids, [])

    def undo(self, project_id: str, edit_id: str) -> str:
        """Take a change back, or give one up that does not fit any more. Returns the document."""
        cut, tools = self._prepared(self._edit(project_id, edit_id).document_id, project_id)
        with db.session() as session:
            edit = session.get_one(ChunkEditRow, edit_id)
            if edit.state == ChunkEditState.UNDONE:
                raise ConflictError(
                    "This change was taken back already.",
                    next_step="Load the list again.",
                    code="curation.already_undone",
                )
            fitted = _applied(session, edit.document_id)
            _end(edit)
            if cut is not None:
                self._replay(session, cut, tools)
                if _applied(session, edit.document_id) != fitted - {edit.id}:
                    raise LaterChangeError
            _log(session, "curation.chunk_change_undone", edit)
        self._concepts.settle(project_id, edit.document_id)
        return edit.document_id

    def use_here(
        self, project_id: str, edit_id: str, chunk_id: str, text: str | None = None
    ) -> list[Chunk]:
        """Solve a conflict: make this change on another chunk of the document."""
        edit = self._edit(project_id, edit_id)
        rows, cut = self._usable(project_id, [chunk_id])
        if (
            edit.state != ChunkEditState.CONFLICT
            or edit.kind not in (ChunkEditKind.CHANGE, ChunkEditKind.DROP)
            or cut.document_id != edit.document_id
        ):
            raise ConflictError(
                "This change cannot be made here.",
                next_step="Give it up, and change the chunk by hand.",
                code="curation.change_does_not_fit",
            )
        after = (
            [self._typed(project_id, rows[0], edit.after[0] if text is None else text)]
            if edit.kind == ChunkEditKind.CHANGE
            else []
        )
        return self._make(project_id, ChunkEditKind(edit.kind), [chunk_id], after, instead=edit.id)

    # ---- Read ----------------------------------------------------------------------------

    def page_of(
        self,
        project_id: str,
        page: PageRequest,
        *,
        state: ChunkEditState | None = None,
        document_id: str | None = None,
    ) -> Page[ChunkEdit]:
        """The changes of a project, the newest first."""
        row = ChunkEditRow
        query = sa.select(row).where(row.project_id == project_id)
        if state is not None:
            query = query.where(row.state == state)
        if document_id is not None:
            query = query.where(row.document_id == document_id)
        with db.read_session() as session:
            found = db.paginate(session, query, page, key=row.id, newest_first=True)
            names, texts = self._names_and_texts(session, found.items)
        return Page(
            items=[
                ChunkEdit(
                    edit,
                    names.get(edit.document_id, ""),
                    tuple(texts[key] for key in edit.before if key in texts),
                    tuple(edit.after),
                )
                for edit in found.items
            ],
            next_cursor=found.next_cursor,
        )

    def counts(self, project_id: str) -> Mapping[str, int]:
        """How many changes are in use, and how many wait for a person."""
        with db.read_session() as session:
            rows = session.execute(
                sa.select(ChunkEditRow.state, sa.func.count())
                .where(ChunkEditRow.project_id == project_id)
                .group_by(ChunkEditRow.state)
            )
            return {state: count for state, count in rows}

    def closest(self, edit: ChunkEditRow, before: Sequence[str]) -> Chunk | None:
        """The chunk in use that has the most in common with what the change was made for."""
        cut = self._cut_in_use(edit.project_id, edit.document_id)
        if cut is None:
            return None
        wanted = Counter(words_of(" ".join(before)))
        with db.read_session() as session:
            rows = _in_use(session, cut.id)

        def alike(row: ChunkRow) -> float:
            words = Counter(words_of(own_text(row)))
            return (wanted & words).total() / max(1, (wanted | words).total())

        best = max(rows, key=alike, default=None)
        return None if best is None or alike(best) == 0 else chunk_of(best, cut)

    def beside(self, chunk_id: str) -> Beside | None:
        """What a person changed in this chunk. Nothing for a chunk of the app."""
        with db.read_session() as session:
            row = session.get(ChunkRow, chunk_id)
            if row is None or row.edit_id is None:
                return None
            cut = session.get_one(CutRow, row.cut_id)
            edit = session.get_one(ChunkEditRow, row.edit_id)
            there = session.scalars(
                sa.select(ChunkRow)
                .where(ChunkRow.id.in_(row.origins or []))
                .order_by(ChunkRow.ordinal)
            ).all()
        old = [own_text(it) for it in there]
        return Beside(
            tuple(chunk_of(it, cut) for it in there),
            tuple(self.difference(old, [own_text(row)])),
            edit,
        )

    @staticmethod
    def difference(one: Iterable[str], two: Iterable[str]) -> list[Segment]:
        """What stands only in the first texts, and what only in the second."""
        return list(changes(_sentences("\n\n".join(one)), _sentences("\n\n".join(two))))

    def instead_of(self, chunk_id: str) -> list[Chunk]:
        """What is in use now where this chunk was. Empty when it was dropped, or is out of date."""
        with db.read_session() as session:
            row = session.get(ChunkRow, chunk_id)
            if row is None or row.in_use:
                return []
            cut = session.get_one(CutRow, row.cut_id)
            origins = set(row.origins or [row.id])
            rows = _in_use(session, cut.id)
        return [chunk_of(it, cut) for it in rows if origins & set(it.origins or [it.id])]

    def may_change(self, project_id: str, chunk_id: str) -> bool:
        try:
            self._usable(project_id, [chunk_id])
        except ChunkNotInUseError:
            return False
        return True

    def following(self, chunk_id: str) -> Chunk | None:
        """The next chunk in use in the same document."""
        with db.read_session() as session:
            row = session.get(ChunkRow, chunk_id)
            if row is None:
                return None
            cut = session.get_one(CutRow, row.cut_id)
            rows = _in_use(session, cut.id)
        later = (it for it in rows if (it.ordinal, it.part) > (row.ordinal, row.part))
        following = next(later, None)
        return None if following is None else chunk_of(following, cut)

    def places_to_split(self, chunk_id: str) -> list[tuple[int, int]]:
        """The sentences but the first, in the text after what repeats the chunk before."""
        with db.read_session() as session:
            row = session.get(ChunkRow, chunk_id)
        return [] if row is None else split_sentences(own_text(row))[1:]

    # ---- Parts ---------------------------------------------------------------------------

    def _make(
        self,
        project_id: str,
        kind: ChunkEditKind,
        chunk_ids: Sequence[str],
        after: Sequence[str],
        *,
        instead: str | None = None,
    ) -> list[Chunk]:
        rows, cut = self._usable(project_id, chunk_ids)
        tools = self._chunks.tools(project_id, self._chunks.clean_if_there(cut))
        ids = [row.id for row in rows]
        with db.session() as session:
            if instead is not None:
                _end(session.get_one(ChunkEditRow, instead))
            edits = [
                ChunkEditRow(
                    id=new_id(),
                    project_id=project_id,
                    document_id=cut.document_id,
                    document_version=cut.document_version,
                    kind=kind,
                    before=before,
                    after=[*after],
                    state=ChunkEditState.APPLIED,
                    made_by=_actor(),
                    made_at=utc_now(),
                    ended_by=None,
                    ended_at=None,
                )
                # One for each dropped chunk, so that a person can take one back and keep the others out.
                for before in ([[key] for key in ids] if kind is ChunkEditKind.DROP else [ids])
            ]
            session.add_all(edits)
            cut = self._replay(session, cut, tools)
            if any(edit.state != ChunkEditState.APPLIED for edit in edits):
                raise ChunkNotInUseError  # Somebody else was faster by a moment.
            for edit in edits:
                _log(session, "curation.chunks_changed", edit)
            mine = {edit.id for edit in edits}
            made = [chunk_of(row, cut) for row in _in_use(session, cut.id) if row.edit_id in mine]
        self._concepts.settle(project_id, cut.document_id)
        return made

    def _replay(self, session: Session, cut: CutRow, tools: Tools) -> CutRow:
        """Also keeps the sizes of the set right."""
        cut = session.get_one(CutRow, cut.id)
        before = Counter(row.token_count for row in _in_use(session, cut.id))
        replay(session, cut, tools)
        after = Counter(row.token_count for row in _in_use(session, cut.id))
        chunk_set = session.get_one(ChunkSetRow, cut.chunk_set_id)
        sizes = Counter({size: count for size, count in chunk_set.sizes})
        sizes.subtract(before)
        sizes.update(after)
        chunk_set.sizes = [[size, count] for size, count in sorted(sizes.items()) if count > 0]
        return cut

    def _usable(self, project_id: str, chunk_ids: Sequence[str]) -> tuple[list[ChunkRow], CutRow]:
        """These chunks, in this order, if a person may change them now."""
        wanted = list(dict.fromkeys(chunk_ids))
        with db.read_session() as session:
            found = {
                row.id: row
                for row in session.scalars(sa.select(ChunkRow).where(ChunkRow.id.in_(wanted)))
            }
            rows = [found[key] for key in wanted if key in found]
            cuts = {row.cut_id for row in rows}
            cut = session.get(CutRow, cuts.pop()) if len(cuts) == 1 else None
        if len(rows) < len(wanted) or not rows:
            raise ChunkNotInUseError
        if cut is None:
            raise ChunkEditNotValidError(
                "These chunks come from different documents.",
                next_step="Choose chunks of one document.",
            )
        now = self._cut_in_use(project_id, cut.document_id)
        if now is None or now.id != cut.id or not all(row.in_use for row in rows):
            raise ChunkNotInUseError
        return rows, cut

    def _cut_in_use(self, project_id: str, document_id: str) -> CutRow | None:
        """The chunks of this document in the set that datasets use, if they are up to date."""
        return self._chunks.cut_in_use(project_id, document_id)

    def _prepared(self, document_id: str, project_id: str) -> tuple[CutRow | None, Tools]:
        cut = self._chunks.current_cut(project_id, document_id)
        clean = None if cut is None else self._chunks.clean_if_there(cut)
        return cut, self._chunks.tools(project_id, clean)

    def _edit(self, project_id: str, edit_id: str) -> ChunkEditRow:
        with db.read_session() as session:
            row = session.get(ChunkEditRow, edit_id)
        if row is None or row.project_id != project_id:
            raise NotFoundError(
                "This change is not in the list any more.",
                next_step="Load the list again.",
                code="curation.chunk_change_not_found",
            )
        return row

    def _typed(self, project_id: str, row: ChunkRow, text: str) -> str:
        """The text that a person typed, checked, and without personal data."""
        text = text.replace("\r\n", "\n").strip()
        if not text:
            raise ChunkEditNotValidError(
                "The text is empty.", next_step="Drop the chunk when you do not want to use it."
            )
        if text == own_text(row).strip():
            raise ChunkEditNotValidError(
                "The text is the same as before.", next_step="Change the text, or close it."
            )
        _refuse_size(text)
        found = self._screening.for_typed_text(project_id)(text, own_text(row))
        if found.hold_for:
            kinds = ", ".join(TITLES.get(kind, kind).lower() for kind in found.hold_for)
            raise ChunkEditNotValidError(
                f"Your text has personal data that your rules do not allow in training: {kinds}.",
                next_step="Take it out of the text.",
            )
        return found.text

    @staticmethod
    def _names_and_texts(
        session: Session, edits: Sequence[ChunkEditRow]
    ) -> tuple[dict[str, str], dict[str, str]]:
        names: dict[str, str] = {}
        texts: dict[str, str] = {}
        for some in batched({edit.document_id for edit in edits}, 500):
            rows = session.execute(
                sa.select(CutRow.document_id, CutRow.document_name)
                .where(CutRow.document_id.in_(some))
                .order_by(CutRow.created_at)
            )
            names |= {document_id: name for document_id, name in rows}
        for some in batched({key for edit in edits for key in edit.before}, 500):
            found = session.scalars(sa.select(ChunkRow).where(ChunkRow.id.in_(some)))
            texts |= {row.id: own_text(row) for row in found}
        return names, texts


def _in_use(session: Session, cut_id: str) -> Sequence[ChunkRow]:
    row = ChunkRow
    return session.scalars(
        sa.select(row).where(row.cut_id == cut_id, row.in_use).order_by(row.ordinal, row.part)
    ).all()


def _applied(session: Session, document_id: str) -> set[str]:
    row = ChunkEditRow
    return set(
        session.scalars(
            sa.select(row.id).where(
                row.document_id == document_id, row.state == ChunkEditState.APPLIED
            )
        )
    )


def _end(edit: ChunkEditRow) -> None:
    edit.state, edit.ended_by, edit.ended_at = ChunkEditState.UNDONE, _actor(), utc_now()


def _sentences(text: str) -> list[str]:
    return [text[start:end] for start, end in split_sentences(text)]


def _refuse_size(text: str) -> None:
    tokens = estimate_tokens(text)
    if tokens > MAX_SIZE:
        raise ChunkEditNotValidError(
            f"The chunk would have about {tokens:,} tokens. At most {MAX_SIZE:,} are possible.",
            next_step="Make it shorter, or split it.",
        )


def _actor() -> str:
    return registry.get(Security).identity.current().name


def _log(session: Session, action: str, edit: ChunkEditRow) -> None:
    registry.get(Security).audit.record(
        action,
        "chunk_edit",
        edit.id,
        {
            "kind": edit.kind,
            "chunk_count": len(edit.before),
            "document_id": edit.document_id,
            "document_version": edit.document_version,
        },
        project_id=edit.project_id,
        session=session,
    )

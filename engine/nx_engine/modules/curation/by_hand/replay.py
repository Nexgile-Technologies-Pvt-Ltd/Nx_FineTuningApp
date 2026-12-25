"""Makes the changes of a person again, on the chunks that the app cut.

The chunks of the app always stay in the database. The changes of a document are a list, in the order in
which they were made. After each change, each undo and each new cut, the app begins with its own chunks and
goes through this list. A change fits when the same passages stand next to each other as when it was made.
When they do not, it is a conflict, and a person decides. So nothing gets lost, and nothing is put in a place
where it was not meant to be.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import groupby
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.curation import ChunkKind
from nx_engine.contracts.sources import locate

from ..chunking.tokens import DENSE, estimate_tokens
from ..content_id import content_id
from ..models import ChunkEditRow, ChunkRow, CutRow
from ..privacy.redact import harmed_ranges, labels_in
from ..screening import CleanDocument

_WORD = re.compile(rf"[{DENSE}]|[^\W_{DENSE}]+(?:[.,:/'’-][^\W_{DENSE}]+)*")
"""A number such as 1,000.50 or a date is one word, so that a small change in it counts."""
_HEAD = 60
"""Characters of the second part that are looked for in the document, to find where it begins."""


class ChunkEditKind(StrEnum):
    SPLIT = "split"
    JOIN = "join"
    CHANGE = "change"
    """Another text for one chunk."""
    DROP = "drop"


class ChunkEditState(StrEnum):
    APPLIED = "applied"
    CONFLICT = "conflict"
    """Its passage is not in the document any more, or not in this form."""
    UNDONE = "undone"


@dataclass(frozen=True, slots=True)
class Tools:
    """What this needs from outside. It is loaded before the database is busy with the change."""

    typed: Callable[[str, str], str]
    """Redacts what a person typed, as the rules of today say. The second text is what was there before."""
    types: Collection[str]
    """The types of personal data whose labels can stand in a text."""
    clean: CleanDocument | None = None
    """The document in the version that was cut. Without it, both parts of a split keep the whole place."""


type Place = list[int | None]
"""`[start, end, first_page, last_page]`, as `SourcePosition`."""


def own_text(row: ChunkRow) -> str:
    """Without the start that repeats the chunk before or a heading."""
    return row.text[row.repeated_chars :]


def places_of(row: ChunkRow) -> list[Place]:
    return row.places or [[row.start, row.end, row.first_page, row.last_page]]


def words_of(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


def adds_words(text: str, before: str) -> bool:
    """Whether the text has words that are not in the text before, in the same order.

    Leaving words out adds nothing. Another number, or words in another order, do.
    """
    there = iter(words_of(before))
    return not all(word in there for word in words_of(text))


def replay(session: Session, cut: CutRow, tools: Tools) -> None:
    """Say which chunks of this cut are in use, after all changes that were not taken back."""
    rows = list(
        session.scalars(
            sa.select(ChunkRow).where(ChunkRow.cut_id == cut.id).order_by(ChunkRow.ordinal)
        )
    )
    there = {row.id: row for row in rows}
    of_app = {row.id: row for row in rows if row.edit_id is None}
    edits = list(
        session.scalars(
            sa.select(ChunkEditRow)
            .where(
                ChunkEditRow.document_id == cut.document_id,
                ChunkEditRow.state != ChunkEditState.UNDONE,
            )
            .order_by(ChunkEditRow.id)
        )
    )
    before = _texts(session, {key for edit in edits for key in edit.before})
    pieces = list(of_app.values())
    for edit in edits:
        at = _find(pieces, [before[key] for key in edit.before if key in before])
        if at is None or len(before.keys() & set(edit.before)) < len(set(edit.before)):
            edit.state = ChunkEditState.CONFLICT
            continue
        end = at + len(edit.before)
        new = [
            there.setdefault(row.id, row) for row in _make(cut, edit, pieces[at:end], of_app, tools)
        ]
        for row in new:
            row.edit_id = edit.id
        session.add_all(new)
        pieces[at:end] = new
        edit.state = ChunkEditState.APPLIED
    used = {row.id for row in pieces}
    for row in there.values():
        row.in_use = row.id in used
    for _, group in groupby(pieces, key=lambda row: row.ordinal):
        for part, row in enumerate(group):
            row.part = part
    cut.chunk_count = len(pieces)
    cut.edit_count = sum(edit.state == ChunkEditState.APPLIED for edit in edits)
    session.flush()


@dataclass(frozen=True, slots=True)
class _Before:
    id: str
    text: str
    ordinal: int


def _texts(session: Session, chunk_ids: set[str]) -> dict[str, _Before]:
    """What the changes replaced. The rows can belong to an older cut."""
    if not chunk_ids:
        return {}
    rows = session.scalars(sa.select(ChunkRow).where(ChunkRow.id.in_(chunk_ids)))
    return {row.id: _Before(row.id, own_text(row), row.ordinal) for row in rows}


def _find(pieces: Sequence[ChunkRow], before: Sequence[_Before]) -> int | None:
    """Where these stand, one behind the other. When a text stands there more than once, the nearest place."""
    if not before:
        return None
    ids = [row.id for row in pieces]
    if before[0].id in ids:
        at = ids.index(before[0].id)
        if ids[at : at + len(before)] == [row.id for row in before]:
            return at
    texts = [own_text(row) for row in pieces]
    wanted = [row.text for row in before]
    found = [at for at in range(len(texts)) if texts[at : at + len(wanted)] == wanted]
    return min(found, key=lambda at: abs(pieces[at].ordinal - before[0].ordinal), default=None)


def _make(
    cut: CutRow,
    edit: ChunkEditRow,
    old: Sequence[ChunkRow],
    of_app: Mapping[str, ChunkRow],
    tools: Tools,
) -> list[ChunkRow]:
    """The rows that take the place of the old ones. The same change gives the same IDs."""
    if edit.kind == ChunkEditKind.DROP:
        return []
    first = old[0]
    places = [place for row in old for place in places_of(row)]
    if edit.kind == ChunkEditKind.JOIN:
        texts, where = ["\n\n".join(own_text(row) for row in old)], [places]
    elif edit.kind == ChunkEditKind.SPLIT:
        texts, where = list(edit.after), _split(places, edit.after, tools.clean)
    else:
        texts, where = [tools.typed(edit.after[0], own_text(first))], [places]
    origins = list(dict.fromkeys(key for row in old for key in row.origins or [row.id]))
    source = "\n".join(own_text(of_app[key]) for key in origins)
    made = []
    for number, (text, its) in enumerate(zip(texts, where, strict=True)):
        start = first.text[: first.repeated_chars] if number == 0 else ""
        labels = labels_in(text, tools.types)
        made.append(
            ChunkRow(
                id=content_id(
                    "by hand", cut.id, *(r.id for r in old), edit.kind, str(number), text
                ),
                cut_id=cut.id,
                ordinal=first.ordinal,
                part=0,
                in_use=True,
                text=start + text,
                repeated_chars=len(start),
                token_count=max(1, estimate_tokens(start + text)),
                start=its[0][0],
                end=its[-1][1],
                first_page=min((it[2] for it in its if it[2] is not None), default=None),
                last_page=max((it[3] for it in its if it[3] is not None), default=None),
                places=its if len(its) > 1 else None,
                origins=origins,
                added=adds_words(text, source),
                harmed=bool(harmed_ranges(labels)),
                redactions=labels.counts,
                **_common(old),
            )
        )
    return made


def _common(old: Sequence[ChunkRow]) -> dict[str, Any]:
    paths = [row.heading_path for row in old]
    path = []
    for names in zip(*paths, strict=False):
        if len(set(names)) > 1:
            break
        path.append(names[0])
    kinds, languages = {row.kind for row in old}, {row.language for row in old}
    return {
        "heading_path": path,
        "kind": kinds.pop() if len(kinds) == 1 else ChunkKind.TEXT,
        "language": languages.pop() if len(languages) == 1 else None,
        "unchecked": any(row.unchecked for row in old),
    }


def _split(
    places: list[Place], texts: Sequence[str], clean: CleanDocument | None
) -> list[list[Place]]:
    """The place of each part. Both keep the whole place when nobody can find out where the second begins."""
    head = texts[1].split("\n\n", 1)[0][:_HEAD].strip()
    if clean is None or not head:
        return [places, places]
    redacted, done = clean.redacted, 0
    for number, place in enumerate(places):
        start, end = redacted.from_source(place[0] or 0), redacted.from_source(place[1] or 0)
        passage, wanted = redacted.text[start:end], len(texts[0]) - done
        found = [match.start() for match in re.finditer(re.escape(head), passage)]
        if found:
            at = start + min(found, key=lambda one: abs(one - wanted))
            left = _part(clean, start, start + len(redacted.text[start:at].rstrip()))
            parts = [
                [*places[:number], *left],
                [*_part(clean, at, end), *places[number + 1 :]],
            ]
            if all(parts):
                return parts
        done += len(passage) + 2
    return [places, places]


def _part(clean: CleanDocument, start: int, end: int) -> list[Place]:
    if end <= start:
        return []
    first, last = clean.redacted.to_source(start, end)
    pages = [position.page for position in locate(clean.source, first, last)]
    return [[first, last, min(pages, default=None), max(pages, default=None)]]

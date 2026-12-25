"""What a person changed in the text of a document, and the same changes in another reading.

A correction is not stored as a list of changes. The app keeps the text of the parser and the
text after the correction, and compares them when it needs to. Both have the same IDs for the
same passages.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from nx_engine.contracts.sources import (
    FormField,
    PagePosition,
    Passage,
    PassageKind,
    SourcesError,
    Table,
)
from nx_engine.modules.sources.reading import SEPARATOR, Reading, table_text

MAX_PASSAGE_LENGTH = 100_000
"""More characters than fit on a page (proposed)."""


class CorrectionError(SourcesError):
    code = "sources.correction_not_valid"
    status = 422


@dataclass(frozen=True, slots=True)
class NewPassage:
    """Text that the parser did not see."""

    page: int
    after: str | None
    """The passage before it. ``None`` puts it at the top of its page."""
    text: str


@dataclass(frozen=True, slots=True)
class Correction:
    """What a person typed. Every ID is one of the text that they saw."""

    texts: Mapping[str, str] = field(default_factory=dict)
    cells: Mapping[str, Mapping[tuple[int, int], str]] = field(default_factory=dict)
    """For tables: the new text of a cell, by its row and column."""
    removed: frozenset[str] = frozenset()
    added: tuple[NewPassage, ...] = ()


class ChangeKind(StrEnum):
    CHANGED = "changed"
    REMOVED = "removed"
    ADDED = "added"


@dataclass(frozen=True, slots=True)
class Change:
    kind: ChangeKind
    page: int
    before: Passage | None
    after: Passage | None
    follows: str | None = None
    """For added text: what the parser had read in the passage before it."""
    ordinal: int = 0
    """How many passages of the same page had the same text before this one."""
    already: int = 0
    """How many passages of the page had the corrected text without a person."""


# A person corrects a text


def correct(reading: Reading, wanted: Correction) -> Reading:
    """The same reading with the corrections of a person. The other passages keep their IDs.

    Raises ``CorrectionError`` when the corrections do not belong to this text.
    """
    known = {passage.id: passage for passage in reading.passages}
    _check(reading, known, wanted)
    added: dict[str | None, list[NewPassage]] = defaultdict(list)
    tops: dict[int, list[NewPassage]] = defaultdict(list)
    for new in wanted.added:
        if new.after is None:
            tops[new.page].append(new)
        else:
            added[new.after].append(new)
    ids = _new_ids(known, len(wanted.added))
    passages: list[Passage] = []
    for old in reading.passages:
        first_page = old.positions[0].page if old.positions else 1
        for page in sorted(page for page in tops if page <= first_page):
            passages += [_added(next(ids), new) for new in tops.pop(page)]
        if old.id not in wanted.removed:
            passages.append(_retyped(old, wanted))
        passages += [_added(next(ids), new) for new in added[old.id]]
    for page in sorted(tops):
        passages += [_added(next(ids), new) for new in tops[page]]
    return _put_together(reading, passages)


def _check(reading: Reading, known: Mapping[str, Passage], wanted: Correction) -> None:
    named = {
        *wanted.texts,
        *wanted.cells,
        *wanted.removed,
        *(new.after for new in wanted.added if new.after is not None),
    }
    if not named <= known.keys():
        raise CorrectionError(
            "A passage that you corrected is not in this text any more.",
            "Load the document again, and correct it as it is now.",
        )
    for id_, cells in wanted.cells.items():
        table = known[id_].table
        places = {(cell.row, cell.column) for cell in table.cells} if table else set()
        if not cells.keys() <= places:
            raise CorrectionError(
                "A cell that you corrected is not in this table.", "Load the document again."
            )
    for new in wanted.added:
        if not 1 <= new.page <= max(1, len(reading.pages)):
            raise CorrectionError(
                f"The document has no page {new.page}.", "Add the text on one of its pages."
            )
        if not new.text.strip():
            raise CorrectionError("The added text is empty.", "Type the text, or do not add it.")
    longest = max(
        (len(text) for text in [*wanted.texts.values(), *(new.text for new in wanted.added)]),
        default=0,
    )
    if longest > MAX_PASSAGE_LENGTH:
        raise CorrectionError(
            f"One passage can have {MAX_PASSAGE_LENGTH:,} characters.", "Add it in several parts."
        )


def _new_ids(known: Iterable[str], count: int) -> Iterator[str]:
    """IDs that a parser never gives, so that it stays clear which text a person added."""
    prefix = next((id_.partition("-")[0] for id_ in known), "text")
    start = f"{prefix}-a"
    first = max((int(id_[len(start) :]) for id_ in known if id_.startswith(start)), default=-1) + 1
    return iter([f"{start}{first + number}" for number in range(count)])


def _added(id_: str, new: NewPassage) -> Passage:
    text = new.text.strip()
    return Passage(
        id=id_,
        index=0,
        kind=PassageKind.PARAGRAPH,
        text=text,
        start=0,
        end=len(text),
        # Where it stands on the page is not known, only on which page.
        positions=(PagePosition(new.page, None, 0, len(text)),),
    )


def _retyped(old: Passage, wanted: Correction) -> Passage:
    cells = wanted.cells.get(old.id)
    if cells and old.table is not None:
        table = replace(
            old.table,
            cells=tuple(
                replace(cell, text=cells.get((cell.row, cell.column), cell.text).strip())
                for cell in old.table.cells
            ),
        )
        return with_text(old, table_text(table), table)
    text = wanted.texts.get(old.id)
    return old if text is None else with_text(old, text.strip(), _retype_table(old.table, text))


def with_text(old: Passage, text: str, table: Table | None) -> Passage:
    """The same passage with other words. Its places on the page stay."""
    if text == old.text:
        return old
    size = max(1, old.end - old.start)
    positions = []
    for position in old.positions:
        # Shares the new text among the places of the old one, by their old sizes.
        start = (position.start - old.start) * len(text) // size
        end = (position.end - old.start) * len(text) // size
        positions.append(replace(position, start=old.start + start, end=old.start + end))
    if positions:
        positions[-1] = replace(positions[-1], end=old.start + len(text))
    return replace(
        old,
        text=text,
        end=old.start + len(text),
        positions=tuple(positions),
        table=table,
        form_field=_retype_field(old.form_field, text),
    )


def _retype_table(table: Table | None, text: str) -> Table | None:
    """A table keeps its cells only when the new text has the same rows and columns."""
    if table is None:
        return None
    rows = [line.split(" | ") for line in text.strip().split("\n")]
    if len(rows) != table.rows or any(len(row) != table.columns for row in rows):
        return None
    cells = tuple(replace(cell, text=rows[cell.row][cell.column]) for cell in table.cells)
    return replace(table, cells=cells)


def _retype_field(field: FormField | None, text: str) -> FormField | None:
    if field is None:
        return None
    label = f"{field.name}:"
    return replace(field, value=text[len(label) :].strip()) if text.startswith(label) else None


def _put_together(reading: Reading, passages: Sequence[Passage]) -> Reading:
    """Counts the characters again, and gives each passage the headings that are above it now."""
    done: list[Passage] = []
    pieces: list[str] = []
    headings: dict[int, str] = {}
    offset = 0
    for passage in passages:
        if not passage.text:
            continue
        shift = offset - passage.start
        level = passage.heading_level
        if level is not None:
            headings = {above: name for above, name in headings.items() if above < level}
        done.append(
            replace(
                passage,
                index=len(done),
                start=offset,
                end=passage.end + shift,
                positions=tuple(
                    replace(p, start=p.start + shift, end=p.end + shift) for p in passage.positions
                ),
                heading_path=() if passage.repeated else tuple(headings.values()),
            )
        )
        if level is not None:
            headings[level] = passage.text
        pieces.append(passage.text)
        offset += len(passage.text) + len(SEPARATOR)
    return replace(reading, text=SEPARATOR.join(pieces), passages=tuple(done))


# What was changed, and the same in another reading


def changes_between(before: Reading, after: Reading) -> list[Change]:
    """What a person changed, in reading order. ``after`` comes from ``before``."""
    old = {passage.id: passage for passage in before.passages}
    new = {passage.id: passage for passage in after.passages}
    texts = Counter((_page_of(passage), passage.text) for passage in before.passages)
    found: list[tuple[int, Change]] = []
    seen: dict[tuple[int, str], int] = defaultdict(int)
    for passage in before.passages:
        page = _page_of(passage)
        ordinal = seen[page, passage.text]
        seen[page, passage.text] += 1
        now = new.get(passage.id)
        if now is None:
            change = Change(ChangeKind.REMOVED, page, passage, None, ordinal=ordinal)
        elif now.text != passage.text:
            already = texts[page, now.text]
            change = Change(
                ChangeKind.CHANGED, page, passage, now, ordinal=ordinal, already=already
            )
        else:
            continue
        found.append((passage.index, change))
    above: Passage | None = None
    for passage in after.passages:
        if passage.id in old:
            above = old[passage.id]
            continue
        page = _page_of(passage)
        follows = above.text if above is not None and _page_of(above) == page else None
        place = above.index if above is not None else -1
        already = texts[page, passage.text]
        change = Change(ChangeKind.ADDED, page, None, passage, follows, already=already)
        found.append((place, change))
    return [change for _, change in sorted(found, key=lambda pair: pair[0])]


@dataclass(frozen=True, slots=True)
class Match:
    """Where an earlier change belongs in another reading of the document."""

    change: Change
    is_done: bool = False
    """The other reading has the corrected text already."""
    passage: Passage | None = None
    """The passage to change or to remove, or the one before the added text."""
    fits: bool = False
    """The other reading has exactly the words that were corrected then."""


def find_again(reading: Reading, changes: Iterable[Change]) -> list[Match]:
    pages: dict[int, list[Passage]] = defaultdict(list)
    for passage in reading.passages:
        pages[_page_of(passage)].append(passage)
    return [_find(pages[change.page], change) for change in changes]


def _find(page: Sequence[Passage], change: Change) -> Match:
    text = change.after.text if change.after is not None else None
    has_it = sum(p.text == text for p in page) > change.already
    if change.before is None:
        if has_it:
            return Match(change, is_done=True)
        if change.follows is None:
            return Match(change, fits=True)
        same = [p for p in page if p.text == change.follows]
        return Match(change, passage=same[0], fits=True) if len(same) == 1 else Match(change)
    same = [p for p in page if p.text == change.before.text]
    if len(same) > change.ordinal:
        return Match(change, passage=same[change.ordinal], fits=True)
    # What was too much is not there any more, or the parser reads it right by itself now.
    return Match(change, is_done=change.after is None or has_it)


def apply_again(reading: Reading, changes: Sequence[Change]) -> Reading | None:
    """The corrections in another reading of the same file, or ``None`` when one does not fit."""
    matches = find_again(reading, changes)
    if not all(match.fits or match.is_done for match in matches):
        return None
    return correct(reading, as_correction(match for match in matches if not match.is_done))


def as_correction(matches: Iterable[Match]) -> Correction:
    texts: dict[str, str] = {}
    cells: dict[str, Mapping[tuple[int, int], str]] = {}
    removed: set[str] = set()
    added: list[NewPassage] = []
    for match in matches:
        change, there = match.change, match.passage
        if change.kind is ChangeKind.ADDED and change.after is not None:
            added.append(NewPassage(change.page, there.id if there else None, change.after.text))
        elif there is None:
            raise ValueError("an earlier correction has no place in this text")
        elif change.after is None:
            removed.add(there.id)
        elif changed := changed_cells(there, change.after):
            cells[there.id] = changed
        else:
            texts[there.id] = change.after.text
    return Correction(texts, cells, frozenset(removed), tuple(added))


def changed_cells(before: Passage, after: Passage) -> dict[tuple[int, int], str]:
    """Empty when the two are not the same table."""
    if before.table is None or after.table is None:
        return {}
    old = {(cell.row, cell.column): cell.text for cell in before.table.cells}
    new = {(cell.row, cell.column): cell.text for cell in after.table.cells}
    if old.keys() != new.keys():
        return {}
    return {place: text for place, text in new.items() if text != old[place]}


def _page_of(passage: Passage) -> int:
    return passage.positions[0].page if passage.positions else 1


__all__ = [
    "Change",
    "ChangeKind",
    "Correction",
    "CorrectionError",
    "Match",
    "NewPassage",
    "apply_again",
    "changed_cells",
    "changes_between",
    "correct",
    "find_again",
]

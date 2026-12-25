"""What a parser found in one file, and how it is kept in the store.

A reading belongs to the content of a file, not to a document. Two documents with
the same file and the same settings share one reading.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any

from nx_engine.contracts.sources import (
    Box,
    DocumentPage,
    DocumentText,
    FormField,
    PageMethod,
    PagePosition,
    Passage,
    PassageKind,
    Table,
    TableCell,
)

FORMAT = "nx.reading/v1"
SEPARATOR = "\n\n"


@dataclass(frozen=True, slots=True)
class ReadPage:
    number: int
    width: float
    height: float
    method: PageMethod
    confidence: float | None = None
    image_digest: str | None = None
    """Only for pictures that a browser cannot show, such as TIFF."""
    note: str | None = None
    """Why the page was read this way, for the person who checks it."""


@dataclass(frozen=True, slots=True)
class Reading:
    text: str
    passages: tuple[Passage, ...]
    pages: tuple[ReadPage, ...]
    parser: str
    languages: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    """Limits that were reached, in plain sentences."""

    @property
    def confidence(self) -> float | None:
        """The lowest value of all pages. One unknown page makes the whole unknown."""
        values = [page.confidence for page in self.pages]
        if not values or None in values:
            return None
        return min(value for value in values if value is not None)


@dataclass(slots=True)
class PartDraft:
    """The part of a passage that stands on one page."""

    page: int
    box: Box | None
    text: str


@dataclass(slots=True)
class PassageDraft:
    kind: PassageKind
    parts: list[PartDraft]
    level: int | None = None
    repeated: bool = False
    confidence: float | None = None
    table: Table | None = None
    form_field: FormField | None = None
    joiner: str = " "
    """Stands between two parts: a space in a sentence, a new line in a table."""


def assemble(
    drafts: Sequence[PassageDraft],
    pages: Sequence[ReadPage],
    *,
    parser: str,
    digest: str,
    languages: Sequence[str] = (),
    notes: Sequence[str] = (),
) -> Reading:
    """Puts the passages in one text, and gives each its place, ID and headings."""
    pieces: list[str] = []
    passages: list[Passage] = []
    headings: dict[int, str] = {}
    offset = 0
    for draft in drafts:
        parts = [part for part in draft.parts if part.text]
        if not parts:
            continue
        positions = []
        start = at = offset
        for number, part in enumerate(parts):
            at += len(draft.joiner) if number else 0
            positions.append(PagePosition(part.page, part.box, at, at + len(part.text)))
            at += len(part.text)
        text = draft.joiner.join(part.text for part in parts)
        if draft.level is not None:
            headings = {k: name for k, name in headings.items() if k < draft.level}
        passages.append(
            Passage(
                id=f"{digest[:16]}-{len(passages)}",
                index=len(passages),
                kind=draft.kind,
                text=text,
                start=start,
                end=at,
                positions=tuple(positions),
                heading_path=() if draft.repeated else tuple(headings.values()),
                heading_level=draft.level,
                repeated=draft.repeated,
                confidence=draft.confidence,
                table=draft.table,
                form_field=draft.form_field,
            )
        )
        if draft.level is not None:
            headings[draft.level] = text
        pieces.append(text)
        offset = at + len(SEPARATOR)
    return Reading(
        text=SEPARATOR.join(pieces),
        passages=tuple(passages),
        pages=tuple(pages),
        parser=parser,
        languages=tuple(languages),
        notes=tuple(notes),
    )


def table_text(table: Table) -> str:
    """One line for each row, with `` | `` between the cells."""
    grid = [["" for _ in range(table.columns)] for _ in range(table.rows)]
    for cell in table.cells:
        grid[cell.row][cell.column] = " ".join(cell.text.split())
    return "\n".join(" | ".join(row) for row in grid)


def as_text(
    reading: Reading, *, document_id: str, version: int, digest: str, corrected: bool
) -> DocumentText:
    return DocumentText(
        document_id=document_id,
        version=version,
        digest=digest,
        text=reading.text,
        passages=reading.passages,
        page_count=len(reading.pages),
        languages=reading.languages,
        confidence=reading.confidence,
        parser=reading.parser,
        corrected=corrected,
        notes=reading.notes,
    )


def as_page(reading: Reading, number: int, *, document_id: str, version: int) -> DocumentPage:
    page = reading.pages[number - 1]
    passages = [p for p in reading.passages if any(q.page == number for q in p.positions)]
    pieces = [
        reading.text[position.start : position.end]
        for passage in passages
        for position in passage.positions
        if position.page == number
    ]
    return DocumentPage(
        document_id=document_id,
        version=version,
        number=number,
        page_count=len(reading.pages),
        width=page.width,
        height=page.height,
        text=SEPARATOR.join(pieces),
        passages=tuple(passages),
        method=page.method,
        confidence=page.confidence,
        note=page.note,
        document_notes=reading.notes,
    )


def replace_passages(reading: Reading, texts: dict[str, str]) -> Reading:
    """The same reading with other words in some passages, as a person corrected them.

    The places on the page stay. A corrected table keeps its cells only when the new
    text still has the same rows and columns.
    """
    known = {passage.id for passage in reading.passages}
    if not texts.keys() <= known:
        raise ValueError("a corrected passage does not exist in this text")
    pieces: list[str] = []
    passages: list[Passage] = []
    offset = 0
    for passage in reading.passages:
        text = texts.get(passage.id, passage.text)
        shift = offset - passage.start
        if text == passage.text:
            positions = tuple(
                replace(p, start=p.start + shift, end=p.end + shift) for p in passage.positions
            )
            table = passage.table
        else:
            positions = _spread(passage, len(text), offset)
            table = _retype_table(passage.table, text)
        end = offset + len(text)
        passages.append(
            replace(passage, text=text, start=offset, end=end, positions=positions, table=table)
        )
        pieces.append(text)
        offset = end + len(SEPARATOR)
    return replace(reading, text=SEPARATOR.join(pieces), passages=tuple(passages))


def _spread(passage: Passage, length: int, offset: int) -> tuple[PagePosition, ...]:
    """Shares a corrected text among the places of the old one, by their old sizes."""
    old = max(1, passage.end - passage.start)
    positions = []
    for position in passage.positions:
        start = (position.start - passage.start) * length // old
        end = (position.end - passage.start) * length // old
        positions.append(replace(position, start=offset + start, end=offset + end))
    positions[-1] = replace(positions[-1], end=offset + length)
    return tuple(positions)


def _retype_table(table: Table | None, text: str) -> Table | None:
    if table is None:
        return None
    rows = [line.split(" | ") for line in text.split("\n")]
    if len(rows) != table.rows or any(len(row) != table.columns for row in rows):
        return None
    cells = tuple(replace(cell, text=rows[cell.row][cell.column]) for cell in table.cells)
    return replace(table, cells=cells)


# The file format


def to_json(reading: Reading) -> bytes:
    """The same reading always gives the same bytes, so it is stored only once."""
    data = {"format": FORMAT, **asdict(reading)}
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def from_json(data: bytes) -> Reading:
    raw: dict[str, Any] = json.loads(data)
    if raw.get("format") != FORMAT:
        raise ValueError("this text was saved in an unknown format")
    return Reading(
        text=raw["text"],
        passages=tuple(_passage(item) for item in raw["passages"]),
        pages=tuple(
            ReadPage(**{**item, "method": PageMethod(item["method"])}) for item in raw["pages"]
        ),
        parser=raw["parser"],
        languages=tuple(raw["languages"]),
        notes=tuple(raw["notes"]),
    )


def _passage(raw: dict[str, Any]) -> Passage:
    table = raw["table"]
    values = {
        **raw,
        "kind": PassageKind(raw["kind"]),
        "positions": tuple(
            PagePosition(**{**p, "box": Box(**p["box"]) if p["box"] else None})
            for p in raw["positions"]
        ),
        "heading_path": tuple(raw["heading_path"]),
        "form_field": FormField(**raw["form_field"]) if raw["form_field"] else None,
        "table": Table(
            table["rows"], table["columns"], tuple(TableCell(**cell) for cell in table["cells"])
        )
        if table
        else None,
    }
    return Passage(**values)


__all__ = [
    "PartDraft",
    "PassageDraft",
    "ReadPage",
    "Reading",
    "as_page",
    "as_text",
    "assemble",
    "from_json",
    "replace_passages",
    "table_text",
    "to_json",
]

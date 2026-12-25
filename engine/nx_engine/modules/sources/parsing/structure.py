"""Turns what the reader found into passages: the rules that a parser does not have.

A table that runs over a page break becomes one table. Lines that stand on many pages are marked,
so that they stay out of the training data. Form fields keep their names. Every passage keeps its
place on the page.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from nx_engine.contracts.sources import Box, FormField, PageMethod, PassageKind, Table, TableCell
from nx_engine.modules.sources.parsing.simple import text_confidence
from nx_engine.modules.sources.reading import (
    PartDraft,
    PassageDraft,
    Reading,
    ReadPage,
    assemble,
    table_text,
)

TABLE_ROWS = 200
"""A longer table is cut into passages of this size, each with the header again (proposed)."""
EDGE = 0.03
"""How far the sides of two parts of a table may differ, as a share of the page (proposed)."""
MARGIN = 0.15
"""Headers and footers stand in this share of the page at its top and bottom (proposed)."""
REPEATS = 3
"""A line in the margin of this many pages, and of half of all pages, is repeated (proposed)."""
FURNITURE = {PassageKind.PAGE_HEADER, PassageKind.PAGE_FOOTER}


def build(
    found: Mapping[str, Any],
    *,
    parser: str,
    digest: str,
    image_digests: Sequence[str] = (),
) -> Reading:
    drafts = [_draft(item) for item in found["items"]]
    _lower_headings(drafts)
    _mark_repeated(drafts, len(found["pages"]))
    drafts = _join_tables(drafts)
    drafts = [piece for draft in drafts for piece in _cut_table(draft)]
    _add_fields(drafts, found.get("fields", ()))
    pages = _pages(found["pages"], drafts, image_digests)
    return assemble(
        drafts,
        pages,
        parser=parser,
        digest=digest,
        languages=_languages(drafts),
        notes=found["notes"],
    )


def _draft(item: Mapping[str, Any]) -> PassageDraft:
    parts = [
        PartDraft(part["page"], Box(*part["box"]) if part["box"] else None, part["text"])
        for part in item["parts"]
    ]
    kind, repeated = PassageKind(item["kind"]), item["layer"] == "furniture"
    if repeated and kind not in FURNITURE:
        kind = PassageKind.OTHER
    draft = PassageDraft(
        kind,
        parts,
        level=None if repeated else item["level"],
        repeated=repeated,
        confidence=item["confidence"],
        joiner=item["joiner"],
    )
    if item["table"] is not None:
        raw = item["table"]
        cells = tuple(TableCell(**cell) for cell in raw["cells"])
        _set_table(draft, Table(raw["rows"], raw["columns"], cells))
    return draft


def _set_table(draft: PassageDraft, table: Table) -> None:
    draft.table = table
    draft.joiner = "\n"
    if len(draft.parts) == 1:
        draft.parts[0].text = table_text(table)


def _lower_headings(drafts: Iterable[PassageDraft]) -> None:
    """The title of the document stands above all headings."""
    drafts = list(drafts)
    if any(draft.kind is PassageKind.TITLE for draft in drafts):
        for draft in drafts:
            if draft.kind is PassageKind.HEADING and draft.level is not None:
                draft.level += 1
            elif draft.kind is PassageKind.TITLE:
                draft.level = 1


# Lines that stand on many pages


def _mark_repeated(drafts: Sequence[PassageDraft], page_count: int) -> None:
    seen: dict[tuple[str, bool], list[PassageDraft]] = defaultdict(list)
    for draft in drafts:
        if draft.repeated or draft.table or len(draft.parts) != 1 or draft.parts[0].box is None:
            continue
        box = draft.parts[0].box
        if box.bottom <= MARGIN or box.top >= 1 - MARGIN:
            text = " ".join(draft.parts[0].text.split())
            if draft.kind is not PassageKind.HEADING:
                # The page number changes from page to page. "Part 1" and "Part 2" are headings.
                text = re.sub(r"\d+", "0", text)
            seen[text, box.bottom <= MARGIN].append(draft)
    for (_, at_top), group in seen.items():
        pages = {draft.parts[0].page for draft in group}
        if len(pages) >= max(REPEATS, page_count / 2):
            for draft in group:
                draft.repeated, draft.level = True, None
                draft.kind = PassageKind.PAGE_HEADER if at_top else PassageKind.PAGE_FOOTER


# Tables


def _join_tables(drafts: Sequence[PassageDraft]) -> list[PassageDraft]:
    """Joins the parts of a table that a page break has cut."""
    joined: list[PassageDraft] = []
    last: PassageDraft | None = None  # the last passage that is no header or footer
    waiting: list[PassageDraft] = []  # headers and footers between two parts of a table
    for draft in drafts:
        if draft.repeated:
            waiting.append(draft)
            continue
        if last is not None and last.table and draft.table and _continues(last, draft):
            _append_rows(last, draft)
            continue
        joined += [*waiting, draft]
        waiting = []
        last = draft
    return joined + waiting


def _continues(first: PassageDraft, second: PassageDraft) -> bool:
    above, below = first.parts[-1], second.parts[0]
    if below.page != above.page + 1 or above.box is None or below.box is None:
        return False
    if first.table is None or second.table is None or first.table.columns != second.table.columns:
        return False
    if (
        abs(above.box.left - below.box.left) > EDGE
        or abs(above.box.right - below.box.right) > EDGE
        or below.box.top > 0.5
    ):
        return False
    if _header(first.table) and _header(first.table) == _header(second.table):
        return True
    # The table models call the first row a header even when it is not one.
    return above.box.bottom > 0.7 and (
        second.table.header_rows == 0 or _looks_like_data(first.table, second.table)
    )


def _row(table: Table, number: int) -> list[str]:
    row = [""] * table.columns
    for cell in table.cells:
        if cell.row == number:
            row[cell.column] = " ".join(cell.text.split())
    return row


def _header(table: Table) -> list[list[str]]:
    return [_row(table, number) for number in range(table.header_rows)]


def _looks_like_data(first: Table, second: Table) -> bool:
    """Whether the first row of the second table has numbers where the first table has them."""
    start = first.header_rows
    body = [_row(first, number) for number in range(start, first.rows)]
    top = _row(second, 0)
    with_numbers = [
        column
        for column in range(first.columns)
        if sum(any(map(str.isdigit, row[column])) for row in body) > len(body) / 2
    ]
    fitting = sum(any(map(str.isdigit, top[column])) for column in with_numbers)
    return bool(with_numbers) and fitting > len(with_numbers) / 2


def _append_rows(first: PassageDraft, second: PassageDraft) -> None:
    table, more = first.table, second.table
    assert table is not None
    assert more is not None
    header = _header(table)
    drop = len(header) if header and header == _header(more) else 0
    shift = table.rows - drop
    rows = tuple(
        replace(cell, row=cell.row + shift, is_header=False)
        for cell in more.cells
        if cell.row >= drop
    )
    first.table = Table(more.rows + shift, table.columns, table.cells + rows)
    lines = table_text(more).split("\n")[drop:]
    for part in second.parts:
        first.parts.append(PartDraft(part.page, part.box, "\n".join(lines)))
    known = [value for value in (first.confidence, second.confidence) if value is not None]
    first.confidence = min(known) if known else None


def _cut_table(draft: PassageDraft) -> list[PassageDraft]:
    """One passage with thousands of rows cannot be used, so it is cut. Each piece has the header."""
    table = draft.table
    if table is None or table.rows <= TABLE_ROWS or len({part.page for part in draft.parts}) > 1:
        return [draft]
    head = table.header_rows if table.header_rows < TABLE_ROWS / 2 else 0
    header = [cell for cell in table.cells if cell.row < head]
    by_row: dict[int, list[TableCell]] = defaultdict(list)
    for cell in table.cells:
        by_row[cell.row].append(cell)
    pieces = []
    for start in range(head, table.rows, TABLE_ROWS - head):
        end = min(table.rows, start + TABLE_ROWS - head)
        cells = [
            replace(cell, row=row - start + head, row_span=min(cell.row_span, end - row))
            for row in range(start, end)
            for cell in by_row[row]
        ]
        piece = replace(draft, parts=[replace(part) for part in draft.parts], table=None)
        _set_table(piece, Table(end - start + head, table.columns, tuple(header + cells)))
        pieces.append(piece)
    return pieces


# Form fields


def _add_fields(drafts: list[PassageDraft], fields: Sequence[Mapping[str, Any]]) -> None:
    """Gives each field its own passage. A paragraph that only repeats the field is replaced."""
    _drop_labels(drafts, fields)
    for raw in fields:
        field = FormField(raw["name"], raw["value"], raw["kind"])
        text = f"{field.name}: {field.value}".strip()
        box = Box(*raw["box"]) if raw["box"] else None
        made = PassageDraft(
            PassageKind.FORM_FIELD, [PartDraft(raw["page"], box, text)], form_field=field
        )
        same = next(
            (
                number
                for number, draft in enumerate(drafts)
                if draft.kind is PassageKind.PARAGRAPH
                and " ".join(draft.parts[0].text.split()) == " ".join(text.split())
            ),
            None,
        )
        if same is not None:
            drafts[same] = made
            continue
        after = [n for n, draft in enumerate(drafts) if draft.parts[-1].page <= raw["page"]]
        drafts.insert(after[-1] + 1 if after else 0, made)


def _drop_labels(drafts: list[PassageDraft], fields: Sequence[Mapping[str, Any]]) -> None:
    """The parser reads the labels of a form as one block of text. The fields say the same better."""
    words: dict[int, set[str]] = defaultdict(set)
    places: dict[int, list[Box]] = defaultdict(list)
    for field in fields:
        if field["box"]:
            words[field["page"]].update(_words(f"{field['name']} {field['value']}"))
            places[field["page"]].append(Box(*field["box"]))
    for draft in list(drafts):
        part = draft.parts[0]
        if draft.kind is not PassageKind.PARAGRAPH or part.box is None or not places[part.page]:
            continue
        top = min(box.top for box in places[part.page]) - 0.01
        bottom = max(box.bottom for box in places[part.page]) + 0.01
        own = _words(part.text)
        known = sum(word in words[part.page] for word in own)
        if part.box.top >= top and part.box.bottom <= bottom and known >= 0.9 * len(own):
            drafts.remove(draft)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


# Pages and languages


def _pages(
    raw: Sequence[Mapping[str, Any]], drafts: Iterable[PassageDraft], images: Sequence[str]
) -> list[ReadPage]:
    texts: Counter[int] = Counter()
    broken: Counter[int] = Counter()
    for draft in drafts:
        for part in draft.parts:
            texts[part.page] += len(part.text)
            broken[part.page] += part.text.count("\ufffd")
    pages = []
    for index, page in enumerate(raw or [{"number": 1, "width": 0.0, "height": 0.0}]):
        number = page["number"]
        if "method" in page:
            method, confidence = PageMethod(page["method"]), page["confidence"]
        elif texts[number]:
            sample = "\ufffd" * broken[number] + "x" * (texts[number] - broken[number])
            method, confidence = PageMethod.TEXT_LAYER, text_confidence(sample)
        else:
            method, confidence = PageMethod.NONE, 1.0
        if index + 1 != number:
            raise ValueError("the pages are not counted from 1")
        pages.append(
            ReadPage(
                number=number,
                width=page["width"],
                height=page["height"],
                method=method,
                confidence=confidence,
                image_digest=images[index] if index < len(images) else None,
                note=page.get("note"),
            )
        )
    return pages


#: Letters that belong to one language or script only. Han letters without kana are Chinese.
_SCRIPTS = {
    "ar": re.compile("[\u0600-\u06ff\ufb50-\ufdff\ufe70-\ufeff]"),
    "he": re.compile("[\u0590-\u05ff]"),
    "ja": re.compile("[\u3040-\u30ff]"),
    "ko": re.compile("[\uac00-\ud7af]"),
    "zh": re.compile("[\u4e00-\u9fff]"),
    "ru": re.compile("[\u0400-\u04ff]"),
    "el": re.compile("[\u0370-\u03ff]"),
    "th": re.compile("[\u0e00-\u0e7f]"),
    "hi": re.compile("[\u0900-\u097f]"),
}


def _languages(drafts: Iterable[PassageDraft]) -> tuple[str, ...]:
    """Only what the letters prove. Many languages share the Latin letters, so they are not named."""
    text = "".join(part.text for draft in drafts for part in draft.parts)
    letters = sum(map(str.isalpha, text))
    counts = {name: len(pattern.findall(text)) for name, pattern in _SCRIPTS.items()}
    if counts["ja"] > 0.05 * letters:
        counts["ja"] += counts.pop("zh")  # Japanese uses Chinese letters as well.
    return tuple(name for name, count in counts.items() if count > 0.1 * letters)


__all__ = ["build"]

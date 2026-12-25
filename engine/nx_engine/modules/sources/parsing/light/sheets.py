"""Excel files: each block of cells on a sheet is a table. The sheets are read row by row."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from xml.etree.ElementTree import Element

from nx_engine.modules.sources.parsers import ReadSettings
from nx_engine.modules.sources.parsing.found import GridTable, Item, a_page, an_item
from nx_engine.modules.sources.parsing.light.package import RELATION, Package

S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
MAIN = "xl/workbook.xml"
DATES = {*range(14, 23), *range(45, 48)}
"""The formats for dates and times that every program knows without a description."""
_QUOTED = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.')
_REFERENCE = re.compile(r"([A-Z]{1,3})([0-9]{1,7})")
_FIRST_DAY = datetime(1899, 12, 30)  # noqa: DTZ001 a sheet knows no time zone
_FIRST_DAY_MAC = datetime(1904, 1, 1)  # noqa: DTZ001


@dataclass
class _Sheet:
    cells: dict[tuple[int, int], str] = field(default_factory=dict)
    joined: list[tuple[int, int, int, int]] = field(default_factory=list)
    """First row, first column, last row, last column."""
    without_result: int = 0
    read_rows: int | None = None
    """Set when the sheet is longer than the limit."""


def read_sheets(package: Package, settings: ReadSettings) -> dict[str, Any]:
    book = package.tree(MAIN)
    about = book.find(f"{S}workbookPr")
    mac = about is not None and about.get("date1904") in {"1", "true"}
    start = _FIRST_DAY_MAC if mac else _FIRST_DAY
    parts = package.relations(MAIN)
    by_kind = {kind: part for kind, part in parts.values()}
    texts = _shared_texts(package, by_kind.get("sharedStrings"))
    dates = _date_styles(package, by_kind.get("styles"))
    listed = [
        (sheet.get("name", ""), sheet.get("state", "visible"), parts[key][1])
        for sheet in book.iterfind(f"{S}sheets/{S}sheet")
        if (key := sheet.get(f"{RELATION}id", "")) in parts
        and parts[key][0] == "worksheet"
        and package.has(parts[key][1])
    ]
    items: list[Item] = []
    pages: list[dict[str, Any]] = []
    notes: list[str] = []
    missing = 0
    for number, (name, state, part) in enumerate(listed[: settings.max_pages], 1):
        if state != "visible":
            notes.append(f"The sheet “{name}” is hidden in the file. It was read as well.")
        sheet = _read(package, part, texts, dates, start, settings)
        missing += sheet.without_result
        if sheet.read_rows is not None:
            notes.append(
                f"The sheet “{name}” is longer than the limit. "
                f"The first {sheet.read_rows:,} rows were read."
            )
        tables = [_block(table, number) for table in _tables(sheet)]
        if tables and len(listed) > 1:
            items.append(an_item("heading", name, page=number, level=1))
        items += tables
        pages.append(a_page(number))
    if missing:
        notes.append(
            f"{missing:,} formulas have no stored result, so their cells are empty. "
            "Open the file in Excel and save it once."
        )
    return {"items": items, "pages": pages, "notes": notes}


def _block(table: dict[str, Any], page: int) -> Item:
    if len(table["cells"]) == 1:
        return an_item("paragraph", table["cells"][0]["text"], page=page)  # A title, for example.
    return an_item("table", page=page, table=table)


def _shared_texts(package: Package, part: str | None) -> list[str]:
    if part is None or not package.has(part):
        return []
    return [_text(element) for element in package.walk(part, (f"{S}si",))]


def _text(element: Element) -> str:
    """Without the reading aid for Japanese (``rPh``)."""
    pieces = [child.text or "" for child in element.iterfind(f"{S}t")]
    pieces += [child.text or "" for child in element.iterfind(f"{S}r/{S}t")]
    return "".join(pieces)


def _date_styles(package: Package, part: str | None) -> set[int]:
    """The numbers of the styles that show a number as a date."""
    if part is None or not package.has(part):
        return set()
    root = package.tree(part)
    own = {
        int(form.get("numFmtId", "0")): form.get("formatCode", "")
        for form in root.iterfind(f"{S}numFmts/{S}numFmt")
    }
    return {
        number
        for number, style in enumerate(root.iterfind(f"{S}cellXfs/{S}xf"))
        if _is_date(int(style.get("numFmtId", "0")), own)
    }


def _is_date(number: int, own: dict[int, str]) -> bool:
    if number not in own:
        return number in DATES
    shape = _QUOTED.sub("", own[number].split(";")[0]).lower()
    return "general" not in shape and bool(re.search(r"[dmyhs]", shape))


def _read(
    package: Package,
    part: str,
    texts: list[str],
    dates: set[int],
    start: datetime,
    settings: ReadSettings,
) -> _Sheet:
    sheet = _Sheet()
    last = -1
    for element in package.walk(part, (f"{S}row", f"{S}mergeCells")):
        if element.tag != f"{S}row":
            sheet.joined = [
                span for one in element if (span := _span(one.get("ref", ""))) is not None
            ]
            continue
        if sheet.read_rows is not None:
            continue
        given = element.get("r", "")
        row = int(given) - 1 if given.isdecimal() else last + 1
        if row >= settings.max_rows or len(sheet.cells) >= settings.max_cells:
            sheet.read_rows = last + 1
            continue
        last, column = row, -1
        for cell in element.iterfind(f"{S}c"):
            place = _REFERENCE.fullmatch(cell.get("r", ""))
            column = _column(place[1]) if place else column + 1
            value = _value(cell, texts, dates, start)
            if value.strip():
                sheet.cells[row, column] = value
            elif cell.find(f"{S}f") is not None and cell.find(f"{S}v") is None:
                sheet.without_result += 1
    return sheet


def _column(letters: str) -> int:
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - 64
    return number - 1


def _span(reference: str) -> tuple[int, int, int, int] | None:
    ends = [_REFERENCE.fullmatch(end) for end in reference.split(":")]
    if len(ends) != 2 or ends[0] is None or ends[1] is None:
        return None
    first, second = ends[0], ends[1]
    return int(first[2]) - 1, _column(first[1]), int(second[2]) - 1, _column(second[1])


def _value(cell: Element, texts: list[str], dates: set[int], start: datetime) -> str:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inline = cell.find(f"{S}is")
        return _text(inline) if inline is not None else ""
    stored = cell.find(f"{S}v")
    raw = (stored.text or "") if stored is not None else ""
    if kind == "s":
        return texts[int(raw)] if raw.isdecimal() and int(raw) < len(texts) else ""
    if kind == "b":
        return "TRUE" if raw == "1" else "FALSE"
    if kind == "n" and raw:
        style = cell.get("s", "0")
        return _number(raw, start if style.isdecimal() and int(style) in dates else None)
    return raw


def _number(raw: str, start: datetime | None) -> str:
    """Excel stores 0.1 + 0.2 as 0.30000000000000004, and shows 15 digits at most."""
    try:
        value = float(raw)
    except ValueError:
        return raw
    if start is not None and 0 <= value < 2_958_466:  # the last day of the year 9999
        moment = start + timedelta(days=value)
        moment = (moment + timedelta(milliseconds=500)).replace(microsecond=0)
        if value < 1:
            return f"{moment:%H:%M:%S}"
        return f"{moment:%Y-%m-%d}" if value == int(value) else f"{moment:%Y-%m-%d %H:%M:%S}"
    return str(int(value)) if value == int(value) and abs(value) < 1e15 else f"{value:.15g}"


def _tables(sheet: _Sheet) -> Iterator[dict[str, Any]]:
    """Cells that touch each other, also at a corner, are one table. Empty rows and columns
    stand between two tables."""
    covers = {}
    for first_row, first, last_row, last in sheet.joined:
        if (first_row, first) in sheet.cells and (last_row - first_row) * (last - first) < 10_000:
            for row in range(first_row, last_row + 1):
                for column in range(first, last + 1):
                    covers[row, column] = (first_row, first, last_row, last)
    waiting = dict.fromkeys(sorted({*sheet.cells, *covers}))
    while waiting:
        top_left = next(iter(waiting))
        del waiting[top_left]
        group, edge = [top_left], [top_left]
        while edge:
            row, column = edge.pop()
            for near in (
                (row + down, column + right) for down in (-1, 0, 1) for right in (-1, 0, 1)
            ):
                if near in waiting:
                    del waiting[near]
                    group.append(near)
                    edge.append(near)
        yield _grid(sheet, covers, group)


def _grid(
    sheet: _Sheet,
    covers: dict[tuple[int, int], tuple[int, int, int, int]],
    group: list[tuple[int, int]],
) -> dict[str, Any]:
    by_row: dict[int, dict[int, tuple[int, int]]] = {}
    left = min(column for _, column in group)
    rows = sorted({row for row, _ in group})
    for row, column in group:
        span = covers.get((row, column))
        if span is None:
            by_row.setdefault(row, {})[column] = (1, 1)
        elif span[:2] == (row, column):
            by_row.setdefault(row, {})[column] = (span[2] - row + 1, span[3] - column + 1)
    grid = GridTable()
    for row in range(rows[0], rows[-1] + 1):
        grid.start_row()
        at = left
        for column, (down, right) in sorted(by_row.get(row, {}).items()):
            grid.skip(column - at)
            grid.add(sheet.cells[row, column], rows=down, columns=right)
            at = column + right
    return grid.finish(first_row_is_header=True)

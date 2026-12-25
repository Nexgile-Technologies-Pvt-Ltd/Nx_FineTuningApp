"""What a reader found in a file, before ``structure.build`` makes passages of it.

The document reader sends this as JSON from its own program. The other readers use the functions
here, so that all of them share the same rules for long tables, repeated lines and form fields.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from nx_engine.modules.sources.parsing.reader.forms import a_field

type Place = tuple[float, float, float, float]
"""Left, top, right and bottom, as shares of the page."""
type Item = dict[str, Any]

FURNITURE = "furniture"
"""What stands around the content, such as the menu of a web page."""


def an_item(
    kind: str,
    text: str = "",
    *,
    page: int = 1,
    box: Place | None = None,
    level: int | None = None,
    is_furniture: bool = False,
    table: dict[str, Any] | None = None,
) -> Item:
    return {
        "kind": kind,
        "level": level,
        "layer": FURNITURE if is_furniture else "body",
        "parts": [{"page": page, "box": box, "text": text}],
        "joiner": " ",
        "confidence": None,
        "table": table,
    }


def a_page(
    number: int,
    width: float = 0.0,
    height: float = 0.0,
    *,
    method: str | None = None,
    confidence: float | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Without a method, the shared rules work it out from the text of the page."""
    page = {"number": number, "width": width, "height": height}
    return (
        page
        if method is None
        else {**page, "method": method, "confidence": confidence, "note": note}
    )


def plain_table(rows: Sequence[Sequence[str]]) -> dict[str, Any]:
    """A table without joined cells. Its first row is the header, as in most lists."""
    table = GridTable()
    for number, row in enumerate(rows):
        table.start_row()
        for text in row:
            table.add(text, is_header=number == 0 and len(rows) > 1)
    return table.finish()


class GridTable:
    """Puts the cells of a table in rows and columns, also when some are joined."""

    def __init__(self) -> None:
        self._cells: list[dict[str, Any]] = []
        self._taken: set[tuple[int, int]] = set()
        self._row = -1
        self._column = 0

    @property
    def size(self) -> int:
        return len(self._cells)

    def start_row(self) -> None:
        self._row += 1
        self._column = 0

    def skip(self, columns: int) -> None:
        self._column += columns

    def add(
        self, text: str, *, rows: int = 1, columns: int = 1, is_header: bool = False
    ) -> dict[str, Any]:
        """The cell takes the next free place in the row."""
        self._row = max(0, self._row)
        while (self._row, self._column) in self._taken:
            self._column += 1
        rows, columns = max(1, min(rows, 1000)), max(1, min(columns, 1000))
        if rows > 1:
            self._taken |= {
                (self._row + down, self._column + right)
                for down in range(1, rows)
                for right in range(columns)
            }
        cell = {
            "row": self._row,
            "column": self._column,
            "text": " ".join(text.split()),
            "row_span": rows,
            "column_span": columns,
            "is_header": is_header,
        }
        self._cells.append(cell)
        self._column += columns
        return cell

    def finish(self, *, first_row_is_header: bool = False) -> dict[str, Any]:
        """A cell never reaches over the last row or column that has a cell of its own."""
        cells = self._cells
        rows = max((cell["row"] for cell in cells), default=-1) + 1
        columns = max((cell["column"] for cell in cells), default=-1) + 1
        for cell in cells:
            cell["row_span"] = min(cell["row_span"], rows - cell["row"])
            cell["column_span"] = min(cell["column_span"], columns - cell["column"])
        if first_row_is_header and rows > 1 and not any(cell["is_header"] for cell in cells):
            for cell in cells:
                cell["is_header"] = cell["row"] == 0
        return {"rows": rows, "columns": columns, "cells": cells}


__all__ = ["GridTable", "Item", "Place", "a_field", "a_page", "an_item", "plain_table"]

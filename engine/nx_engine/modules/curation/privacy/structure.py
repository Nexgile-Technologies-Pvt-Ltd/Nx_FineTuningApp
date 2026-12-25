"""Uses tables, form fields and document properties to find more, and says what is left.

A cell under the header "Employee" is a name, whatever it looks like.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from nx_engine.contracts.sources import DocumentText, Passage

from .detect import Hint


@dataclass(frozen=True, slots=True)
class Coverage:
    """Where personal data can stand, and whether this version looks there."""

    place: str
    covered: bool
    note: str


#: Shown next to every report, so that nobody has to guess.
COVERAGE = (
    Coverage("Text and headings", True, "All rules apply."),
    Coverage("Tables", True, "All rules apply, and column headers such as “Employee” help."),
    Coverage("Form fields", True, "All rules apply, and field names such as “Phone” help."),
    Coverage(
        "File names",
        True,
        "The name that travels with a chunk is redacted. The Sources screen shows the real one.",
    ),
    Coverage(
        "Text in scanned pages and pictures",
        True,
        "Only as far as text recognition could read it. A misread name is not found.",
    ),
    Coverage(
        "Document properties, such as the author",
        True,
        "They never become part of a chunk, so they cannot reach training.",
    ),
    Coverage(
        "Faces, signatures and handwriting",
        False,
        "Pictures are not checked. They do not become part of a chunk either.",
    ),
    Coverage(
        "Facts that point to one person",
        False,
        "“The only surgeon in our smallest branch” names nobody and is not found.",
    ),
    Coverage(
        "Health, faith, union membership and other sensitive facts",
        False,
        "Not found as such. Add your own words or patterns when they appear in your documents.",
    ),
)


def hints_for(document: DocumentText) -> tuple[Hint, ...]:
    """Places that a table header or a field name marks."""
    hints: list[Hint] = []
    for passage in document.passages:
        if passage.table is not None:
            hints += _table_hints(passage)
        elif passage.form_field is not None and passage.form_field.value.strip():
            start = passage.text.rfind(passage.form_field.value)
            if start >= 0:
                begin = passage.start + start
                end = begin + len(passage.form_field.value)
                hints.append(Hint(begin, end, passage.form_field.name))
    return tuple(hints)


def _table_hints(passage: Passage) -> Iterator[Hint]:
    table = passage.table
    assert table is not None
    headers: dict[int, str] = {}
    position = 0
    # The text of a table holds its cells row by row, so one search from left to right
    # finds each of them.
    for cell in sorted(table.cells, key=lambda cell: (cell.row, cell.column)):
        start = passage.text.find(cell.text, position) if cell.text else -1
        if start < 0:
            continue
        position = start + len(cell.text)
        if cell.is_header:
            for column in range(cell.column, cell.column + cell.column_span):
                headers[column] = cell.text
        elif cell.column in headers:
            begin = passage.start + start
            yield Hint(begin, begin + len(cell.text), headers[cell.column])

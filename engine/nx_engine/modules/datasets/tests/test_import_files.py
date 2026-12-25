"""The files in `fixtures/datasets/formats`, read, written and read again."""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path

import pytest
from nx_engine.contracts.datasets import ExportFormat, FormatNotPossibleError, NewRow
from nx_engine.modules.datasets import reading
from nx_engine.modules.datasets.digest import content_digest
from nx_engine.modules.datasets.export import write
from nx_engine.modules.datasets.imports import ImportSettings, suggest, understand
from nx_engine.modules.datasets.shapes import Reading
from nx_engine.modules.datasets.tests.test_imports import stored

FILES = Path(__file__).parents[5] / "fixtures" / "datasets" / "formats"
E = ExportFormat
# The rows and the left out records of each file, and the formats that cannot hold its rows.
NO_CALLS, NO_TURNS, PLAIN = {E.ALPACA, E.CSV}, {E.CSV}, set[ExportFormat]()
EXPECTED: dict[str, tuple[int, list[int], set[ExportFormat]]] = {
    "openai-chat.jsonl": (3, [], {*NO_CALLS, E.SHAREGPT, E.PREFERENCE}),
    "openai-preference.jsonl": (1, [], {E.CHAT}),
    "trl-preference.jsonl": (2, [], {E.CHAT}),
    "trl-prompt-completion.jsonl": (1, [], {E.PREFERENCE}),
    "alpaca.json": (2, [], {*NO_TURNS, E.PREFERENCE}),
    "sharegpt.json": (1, [], {*NO_CALLS, E.PREFERENCE}),
    "chat.parquet": (1, [], {E.PREFERENCE}),
    "table-german-cp1252.csv": (2, [], {E.PREFERENCE}),
    "mixed-utf16.jsonl": (3, [4, 5, 6], {E.PREFERENCE}),
}


def read(data: bytes) -> tuple[list[tuple[int, Reading]], reading.Layout]:
    file = io.BytesIO(data)
    layout = reading.look(file)
    first = next(reading.records(file, layout)).value or {}
    said = ImportSettings()
    if "Frage" in first:
        said = ImportSettings(columns=suggest(list(first)))
    file.seek(0)
    return [(r.place, understand(r, layout, said)) for r in reading.records(file, layout)], layout


def rows_of(data: bytes) -> list[NewRow]:
    return [found.row for _, found in read(data)[0] if found.row]


@pytest.mark.parametrize("name", EXPECTED)
def test_every_record_becomes_a_row_or_says_why_not(name: str) -> None:
    found, _ = read((FILES / name).read_bytes())
    rows, bad, _ = EXPECTED[name]
    assert [place for place, f in found if f.row is None] == bad
    assert all(f.problem for _, f in found if f.row is None)
    assert sum(f.row is not None for _, f in found) == rows


@pytest.mark.parametrize("format", ExportFormat)
@pytest.mark.parametrize("name", EXPECTED)
def test_written_and_read_again(name: str, format: ExportFormat) -> None:
    rows = rows_of((FILES / name).read_bytes())
    file = io.BytesIO()
    if format in EXPECTED[name][2]:
        with pytest.raises(FormatNotPossibleError):
            write([stored(row, i) for i, row in enumerate(rows)], format, file)
        return
    write([stored(row, i) for i, row in enumerate(rows)], format, file)
    # What a format cannot say about a row, such as its category, is not part of this comparison.
    bare = [replace(row, category=None) for row in rows]
    again = [replace(row, category=None) for row in rows_of(file.getvalue())]
    assert [content_digest(row) for row in again] == [content_digest(row) for row in bare]


def test_every_file_of_the_folder_is_tested() -> None:
    assert {p.name for p in FILES.iterdir()} - {"README.md"} == set(EXPECTED)


def test_the_old_encoding_is_guessed_and_the_user_is_told() -> None:
    found, layout = read((FILES / "table-german-cp1252.csv").read_bytes())
    assert (layout.encoding, layout.encoding_guessed) == ("cp1252", True)
    row = found[1][1].row
    assert row is not None
    assert [m.content for m in row.messages] == [
        "Was kostet eine Prüfung?",
        "50 €, für Mitglieder nichts",
    ]
    assert row.category == "Kosten"

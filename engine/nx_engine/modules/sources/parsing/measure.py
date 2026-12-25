"""Reads the documents in ``fixtures/sources`` and compares the result with what is expected.

A developer's tool. The built-in reader needs nothing else:

    uv run python -m nx_engine.modules.sources.parsing.measure --reader built_in

The document reader needs the folder of a developer (see ``packs.DEVELOPER_FOLDER``):

    NX_DOCUMENT_READER=/path/to/folder uv run python -m nx_engine.modules.sources.parsing.measure

And the reader on a server needs an Apache Tika server on this computer:

    … --reader server --server http://127.0.0.1:9998

``--only 07 28`` reads some of them. ``--save folder`` keeps every reading as JSON.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import PassageKind, Table
from nx_engine.modules.sources import filetypes
from nx_engine.modules.sources.parsers import ParseFailedError, ParserMissingError, ReadSettings
from nx_engine.modules.sources.parsing import ParserByType
from nx_engine.modules.sources.parsing.docling import DoclingParser
from nx_engine.modules.sources.parsing.light import LightParser
from nx_engine.modules.sources.parsing.packs import DEVELOPER_FOLDER, DeveloperReader
from nx_engine.modules.sources.parsing.tika import PURPOSE, TikaParser
from nx_engine.modules.sources.readers import ReaderKind
from nx_engine.modules.sources.reading import Reading, to_json

DOCUMENTS = Path(__file__).resolve().parents[5] / "fixtures" / "sources"
WITHOUT_SPACES = {"zh", "ja"}
HEADINGS = {PassageKind.TITLE, PassageKind.HEADING}


@dataclass
class Share:
    right: int = 0
    all: int = 0

    def add(self, right: int, all_: int) -> None:
        self.right += right
        self.all += all_

    def __str__(self) -> str:
        return f"{self.right:,} of {self.all:,}" if self.all else "–"


@dataclass
class Result:
    """What was counted in one document, or in all documents of a type."""

    documents: int = 0
    letters: Share = field(default_factory=Share)
    words: Share = field(default_factory=Share)
    """Here a missing space counts: "ofthe" is neither "of" nor "the"."""
    headings: Share = field(default_factory=Share)
    wrong_headings: int = 0
    cells: Share = field(default_factory=Share)
    tables: Share = field(default_factory=Share)
    """Tables with the right number of rows, columns and header rows, and the same joined cells."""
    fields: Share = field(default_factory=Share)
    pages: Share = field(default_factory=Share)
    """Pages whose text was found in the right way: from the file or with OCR."""
    repeated: Share = field(default_factory=Share)
    seconds: float = 0.0

    def add(self, other: Result) -> None:
        self.documents += other.documents
        self.wrong_headings += other.wrong_headings
        self.seconds += other.seconds
        for name in (
            "letters",
            "words",
            "headings",
            "cells",
            "tables",
            "fields",
            "pages",
            "repeated",
        ):
            share: Share = getattr(other, name)
            getattr(self, name).add(share.right, share.all)


def compare(reading: Reading, expected: Mapping[str, Any]) -> Result:
    result = Result(documents=1)
    body = [passage for passage in reading.passages if not passage.repeated]
    tables = [passage.table for passage in body if passage.table]
    if not expected.get("ignore_text"):
        found = _letters(p.text for p in body if not p.table and not p.form_field)
        wanted = _letters(expected["text"])
        result.letters.add(max(0, len(wanted) - distance(wanted, found)), len(wanted))
        if expected.get("language") not in WITHOUT_SPACES:
            words = " ".join(expected["text"]).split()
            found_words = " ".join(p.text for p in body if not p.table and not p.form_field).split()
            result.words.add(max(0, len(words) - distance(words, found_words)), len(words))
    headings = [_letters([passage.text]) for passage in body if passage.kind in HEADINGS]
    wanted_headings = [_letters([text]) for text in expected["headings"]]
    result.headings.add(sum(text in headings for text in wanted_headings), len(wanted_headings))
    result.wrong_headings = sum(text not in wanted_headings for text in headings)
    for number, wanted_table in enumerate(expected["tables"]):
        table = tables[number] if number < len(tables) else Table(0, 0, ())
        _compare_table(result, table, wanted_table)
    fields = {p.form_field.name: p.form_field.value for p in body if p.form_field}
    for name, value in expected.get("fields", {}).items():
        result.fields.add(fields.get(name) == value, 1)
    methods = expected.get("methods")
    if methods:
        found_methods = [page.method.value for page in reading.pages]
        result.pages.add(
            sum(a == b for a, b in zip(found_methods, methods, strict=False)), len(methods)
        )
    marked = {" ".join(passage.text.split()) for passage in reading.passages if passage.repeated}
    for text in expected.get("repeated", ()):
        result.repeated.add(text in marked, 1)
    return result


def _compare_table(result: Result, table: Table, wanted: Mapping[str, Any]) -> None:
    """The expected rows repeat the text of a joined cell. A table keeps it once, at its start."""
    cells = {(cell.row, cell.column): " ".join(cell.text.split()) for cell in table.cells}
    joined = {
        (cell.row, cell.column, cell.row_span, cell.column_span)
        for cell in table.cells
        if cell.row_span > 1 or cell.column_span > 1
    }
    spans = {tuple(span) for span in wanted["spans"]}
    covered = {
        (row + down, column + right)
        for row, column, rows, columns in spans
        for down in range(rows)
        for right in range(columns)
        if down or right
    }
    for row, texts in enumerate(wanted["rows"]):
        for column, text in enumerate(texts):
            if (row, column) not in covered:
                result.cells.add(cells.get((row, column), "") == text, 1)
    shape = (len(wanted["rows"]), len(wanted["rows"][0]), wanted["header_rows"])
    same = (table.rows, table.columns, table.header_rows) == shape and joined == spans
    result.tables.add(same, 1)


def _letters(texts: Iterable[str]) -> str:
    """Spaces do not count, because Chinese and Japanese lines have none between them."""
    return re.sub(r"\s+", "", "".join(texts))


def distance(one: Sequence[str], other: Sequence[str]) -> int:
    """The number of letters or words to add, remove or change. The bit method of Myers and Hyyrö (2003)."""
    if not one:
        return len(other)
    places: defaultdict[str, int] = defaultdict(int)
    for index, letter in enumerate(one):
        places[letter] |= 1 << index
    full, last = (1 << len(one)) - 1, 1 << (len(one) - 1)
    up, down, count = full, 0, len(one)
    for letter in other:
        same = places[letter]
        diagonal = (((same & up) + up) ^ up) | same | down
        right = down | ~(diagonal | up) & full
        left = up & diagonal
        count += bool(right & last) - bool(left & last)
        right = (right << 1 | 1) & full
        up = (left << 1 | ~(diagonal | right)) & full
        down = right & diagonal
    return count


def table_of(results: Mapping[str, Result]) -> str:
    """The results as Markdown."""
    names = (
        "Type | Documents | Letters | Words | Headings | Table cells | Tables | Form fields | Pages"
    )
    lines = [f"| {names} |", "|" + " --- |" * 9]
    total = Result()
    for result in results.values():
        total.add(result)
    for name, result in [*results.items(), ("**All**", total)]:
        shares = [
            f"{100 * share.right / share.all:.2f} %" if share.all else "–"
            for share in (result.letters, result.words)
        ]
        values = [
            *(name, result.documents, *shares, result.headings, result.cells),
            *(result.tables, result.fields, result.pages),
        ]
        lines.append(f"| {' | '.join(map(str, values))} |")
    return "\n".join(lines)


def _only_this_computer(address: str) -> Security:
    """The stand-in of the network guard, which reaches nothing but this computer."""
    from nx_engine.fakes.security import FakeSecurity

    security, parts = FakeSecurity(), urlsplit(address)
    security.egress.allow(str(parts.hostname), parts.port or 80, PURPOSE, internal=True)
    return security


def main() -> None:
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--reader", choices=list(ReaderKind), default=ReaderKind.DOCUMENTS)
    options.add_argument("--server", default="http://127.0.0.1:9998")
    options.add_argument("--only", nargs="*", default=[])
    options.add_argument("--save", type=Path)
    options.add_argument("--threads", type=int)
    chosen = options.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    say = sys.stdout.write
    expected = json.loads((DOCUMENTS / "expected.json").read_text(encoding="utf-8"))["documents"]
    documents = DoclingParser(
        DeveloperReader(Path(os.environ.get(DEVELOPER_FOLDER, "none"))),
        lambda picture: hashlib.sha256(picture.read()).hexdigest(),
        threads=chosen.threads,
    )
    parser = ParserByType(
        {
            ReaderKind.DOCUMENTS: documents,
            ReaderKind.BUILT_IN: LightParser(),
            ReaderKind.SERVER: TikaParser(
                _only_this_computer(chosen.server), lambda: chosen.server
            ),
        }
    )
    results: dict[str, Result] = {}
    try:
        for wanted in expected:
            name = wanted["file"]
            if chosen.only and name[:2] not in chosen.only:
                continue
            path = DOCUMENTS / "documents" / name
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            settings = ReadSettings(languages=(wanted.get("language", "en"),), reader=chosen.reader)
            started = time.monotonic()
            with path.open("rb") as file:
                media_type = filetypes.detect(file, name).media_type
                try:
                    reading = parser.parse(file, media_type, digest, settings)
                except (ParserMissingError, ParseFailedError):
                    reading = Reading("", (), (), "none")
            one = compare(reading, wanted)
            one.seconds = time.monotonic() - started
            results.setdefault(wanted["group"], Result()).add(one)
            missed = one.letters.all - one.letters.right
            say(
                f"{name}: {one.seconds:.1f} s, {missed} letters wrong, headings {one.headings} "
                f"(+{one.wrong_headings}), cells {one.cells}, tables {one.tables}, "
                f"fields {one.fields}, pages {one.pages}, repeated {one.repeated}\n"
            )
            if chosen.save:
                chosen.save.mkdir(parents=True, exist_ok=True)
                (chosen.save / f"{name}.json").write_bytes(to_json(reading))
    finally:
        documents.close()
    say("\n" + table_of(results) + "\n")


if __name__ == "__main__":
    main()

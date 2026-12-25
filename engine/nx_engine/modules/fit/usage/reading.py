"""Read a CSV or JSONL file as a stream, however large it is.

Only one line is in memory at a time. A digest of the bytes is made on the way, so that the same
file is recognised when it comes again.
"""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, BinaryIO

from nx_engine.contracts.fit import FitError

MAX_CELL = 64 * 1024 * 1024
"""One cell or one JSONL line. A prompt can be long, but a file without line ends must not fill the memory."""

_LOOK_AT = 256 * 1024
_DELIMITERS = (",", ";", "\t", "|")
_MAX_COLUMNS = 1_000
_MAX_DEPTH = 5

# For the whole process. The default of 128 KB refuses files with long prompts.
csv.field_size_limit(MAX_CELL)


class FileKind(StrEnum):
    CSV = "csv"
    JSONL = "jsonl"


@dataclass(frozen=True, slots=True)
class Layout:
    """How the bytes of a file become lines with named values."""

    kind: FileKind
    encoding: str
    delimiter: str = ","
    columns: tuple[str, ...] = ()
    """CSV: the names in the first line. JSONL has none, because each line names its own values."""


@dataclass(frozen=True, slots=True)
class SourceLine:
    """One line of the file. ``problem`` says why it has no values."""

    number: int
    """Its line number as a text editor counts."""
    values: Mapping[str, object]
    problem: str | None = None


def _refuse(code: str, detail: str, next_step: str) -> FitError:
    return FitError(f"usage_{code}", detail, next_step, status=422)


def not_readable(name: str) -> FitError:
    return _refuse(
        "file_not_readable",
        f"The app cannot open “{name}”.",
        "Check that the file is still there and that no other program locks it. Then choose it again.",
    )


class _Counted(io.RawIOBase):
    """Passes bytes on, and keeps their number and digest."""

    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        self.digest = hashlib.sha256()
        self.count = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        block = self._file.read(len(buffer))
        buffer[: len(block)] = block
        self.digest.update(block)
        self.count += len(block)
        return len(block)

    def close(self) -> None:
        self._file.close()
        super().close()


class UsageReader:
    """The lines of one file, from the first to the last. Use it once, as a context manager."""

    def __init__(
        self, file: BinaryIO, layout: Layout, *, only_columns: frozenset[str] | None = None
    ) -> None:
        self._layout = layout
        self._only = only_columns
        self._raw = _Counted(file)
        # A bad byte becomes a visible mark. One line in a wrong encoding must not stop the rest.
        self._text = io.TextIOWrapper(
            io.BufferedReader(self._raw, 1024 * 1024),
            encoding=layout.encoding,
            errors="replace",
            newline="" if layout.kind is FileKind.CSV else None,
        )

    def __enter__(self) -> UsageReader:
        return self

    def __exit__(self, *_: object) -> None:
        self._text.close()

    @property
    def bytes_read(self) -> int:
        return self._raw.count

    def digest(self) -> str:
        """Of all bytes. Call it after the last line."""
        while self._text.buffer.read(1024 * 1024):
            pass
        return self._raw.digest.hexdigest()

    def lines(self) -> Iterator[SourceLine]:
        if self._layout.kind is FileKind.CSV:
            return self._csv_lines()
        return self._json_lines()

    def _csv_lines(self) -> Iterator[SourceLine]:
        columns = self._layout.columns
        wanted = [
            (at, name)
            for at, name in enumerate(columns)
            if self._only is None or name in self._only
        ]
        rows = csv.reader(self._text, delimiter=self._layout.delimiter)
        started = 1
        try:
            next(rows, None)  # the names of the columns
            while True:
                started = rows.line_num + 1
                cells = next(rows, None)
                if cells is None:
                    return
                if not any(cell.strip() for cell in cells):
                    continue
                if len(cells) > len(columns) and any(
                    cell.strip() for cell in cells[len(columns) :]
                ):
                    yield SourceLine(started, {}, "too_many_values")
                    continue
                width = len(cells)
                yield SourceLine(
                    started, {name: cells[at] if at < width else "" for at, name in wanted}
                )
        except csv.Error:
            raise _refuse(
                "csv_broken",
                f"From line {started:,} on, the file is not a readable table. Often a quotation "
                "mark is opened there and never closed.",
                "Correct this line, or export the file again. Nothing was imported.",
            ) from None

    def _json_lines(self) -> Iterator[SourceLine]:
        number = 0
        while True:
            line = self._text.readline(MAX_CELL)
            if not line:
                return
            number += 1
            if len(line) == MAX_CELL and not line.endswith("\n"):
                while (rest := self._text.readline(MAX_CELL)) and not rest.endswith("\n"):
                    pass
                yield SourceLine(number, {}, "line_too_long")
                continue
            if not line.strip():
                continue
            values = parse_json_line(line)
            if values is None:
                yield SourceLine(number, {}, "not_json")
            elif self._only is None:
                yield SourceLine(number, values)
            else:
                yield SourceLine(number, {name: values.get(name) for name in self._only})


def parse_json_line(line: str) -> dict[str, object] | None:
    """The values of one JSONL line. ``{"usage": {"input": 5}}`` becomes ``usage.input``."""
    try:
        found = json.loads(line, parse_float=Decimal, parse_constant=lambda _: None)
    except (ValueError, RecursionError):
        return None
    if not isinstance(found, dict):
        return None
    flat: dict[str, object] = {}
    _flatten(found, "", flat, 0)
    return flat


def _flatten(found: Mapping[str, object], before: str, into: dict[str, object], depth: int) -> None:
    for key, value in found.items():
        name = f"{before}{key}"
        if isinstance(value, dict) and depth < _MAX_DEPTH:
            _flatten(value, f"{name}.", into, depth + 1)
        elif isinstance(value, (dict, list)):
            into[name] = TextOnly()
        else:
            into[name] = value


class TextOnly:
    """A list or a deep object. The import has no use for it, and the screen says "Not read"."""


# --------------------------------------------------------------------------- finding out the layout


def find_layout(open_file: Callable[[], BinaryIO], name: str) -> Layout:
    """Look at the first part of the file, and decide how to read all of it."""
    try:
        with open_file() as file:
            start = file.read(_LOOK_AT)
            whole = len(start) < _LOOK_AT or not file.read(1)
    except OSError:
        raise not_readable(name) from None
    if not start.strip():
        raise _refuse("file_empty", f"“{name}” is empty.", "Export the file again.")
    if start.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
        raise _refuse(
            "is_a_workbook",
            f"“{name}” is a workbook of a spreadsheet program, not a CSV file.",
            "Open it there and save the sheet as CSV.",
        )
    if start.startswith(b"\x1f\x8b"):
        raise _refuse(
            "is_compressed", f"“{name}” is compressed.", "Unpack it first, then choose the result."
        )
    encoding = _encoding(start, whole)
    text = start.decode(encoding, "replace").lstrip("\ufeff")
    if "\x00" in text:
        raise _refuse("not_text", f"“{name}” is not a text file.", "Choose a CSV or JSONL file.")
    return _layout_of(text, encoding, name, whole)


def _encoding(start: bytes, whole: bool) -> str:
    if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(start, final=whole)
    except UnicodeDecodeError:
        return "cp1252"  # what Excel writes as "CSV" on Windows in Western languages
    return "utf-8-sig"


def _layout_of(text: str, encoding: str, name: str, whole: bool) -> Layout:
    first = text.lstrip()
    if first.startswith("["):
        raise _refuse(
            "is_one_list",
            f"“{name}” is one long JSON list.",
            "Export it as JSONL, with one record on each line, or as CSV.",
        )
    if first.startswith("{"):
        line, end, _ = first.partition("\n")
        if parse_json_line(line) is None and (end or whole):
            raise _refuse(
                "json_not_in_lines",
                f"The first line of “{name}” is not a complete JSON record.",
                "Export it as JSONL, with one record on each line.",
            )
        return Layout(FileKind.JSONL, encoding)
    delimiter = _delimiter(text)
    header = next(csv.reader(io.StringIO(text), delimiter=delimiter), [])
    columns = _names(header)
    if len(columns) > _MAX_COLUMNS:
        raise _refuse(
            "too_many_columns",
            f"“{name}” has {len(columns):,} columns. The limit is {_MAX_COLUMNS:,}.",
            "Export only the columns with the usage.",
        )
    if all(re.fullmatch(r"[\s\d.,:/-]*", cell) for cell in header):
        raise _refuse(
            "no_header",
            f"The first line of “{name}” has no names for its columns.",
            "Add a first line with names, such as date, task, model, input_tokens, output_tokens.",
        )
    return Layout(FileKind.CSV, encoding, delimiter, columns)


def _delimiter(text: str) -> str:
    """The mark that splits the first lines into the same number of cells, and into the most."""
    best, best_score = ",", (0, 0)
    for mark in _DELIMITERS:
        rows = csv.reader(io.StringIO(text), delimiter=mark)
        widths = [len(cells) for cells, _ in zip(rows, range(20), strict=False) if cells]
        if not widths or widths[0] < 2:
            continue
        score = (sum(width == widths[0] for width in widths), widths[0])
        if score > best_score:
            best, best_score = mark, score
    return best


def _names(header: list[str]) -> tuple[str, ...]:
    """Every column gets a name of its own, also when two have the same or one has none."""
    seen: dict[str, int] = {}
    names = []
    while header and not header[-1].strip():
        header = header[:-1]
    for at, cell in enumerate(header, start=1):
        name = cell.strip() or f"Column {at}"
        seen[name] = seen.get(name, 0) + 1
        names.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return tuple(names)

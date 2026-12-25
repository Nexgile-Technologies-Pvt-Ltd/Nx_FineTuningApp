"""Read a file of examples as a stream, whatever its container and its text encoding.

The file can be larger than the memory, so nothing here keeps more than one record at a time
(one group of 1,000 for Parquet). A record that cannot be read becomes a `Record` with a
problem, and the reading goes on behind it.
"""

from __future__ import annotations

import codecs
import csv
import io
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, BinaryIO, TextIO

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from nx_engine.contracts.datasets import DatasetsError

HEAD = 1024 * 1024
# The longest record in characters (proposed). A chat of a whole book still fits.
LONGEST = 16 * 1024 * 1024
_BLOCK = 256 * 1024
_EXCERPT = 300
_SPACE = " \t\r\n"


class FileNotReadableError(DatasetsError):
    code = "datasets.file_not_readable"


class Container(StrEnum):
    JSON_LINES = "json_lines"
    JSON_LIST = "json_list"
    CSV = "csv"
    PARQUET = "parquet"


@dataclass(frozen=True, slots=True, kw_only=True)
class Layout:
    """How to read the file."""

    container: Container
    # A Python codec name. None for Parquet.
    encoding: str | None = None
    # The file does not say its encoding, so the user should look at the preview.
    encoding_guessed: bool = False
    delimiter: str = ","


@dataclass(frozen=True, slots=True, kw_only=True)
class Record:
    # The line where it starts, or the number of the row in a Parquet file. Counted from 1.
    place: int
    value: dict[str, Any] | None = None
    problem: str | None = None
    excerpt: str = ""


# The longer marks first, because UTF-32 starts like UTF-16.
_MARKS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
_PACKED = {
    b"PK\x03\x04": "This is a ZIP file or a workbook, such as .xlsx.",
    b"\x1f\x8b": "This is a packed file (gzip).",
    b"\x28\xb5\x2f\xfd": "This is a packed file (zstd).",
}


def _encoding(head: bytes) -> tuple[str, bool]:
    """The encoding of a text, and whether that is only a guess."""
    for mark, name in _MARKS:
        if head.startswith(mark):
            return name, False
    even, odd = head[0::2].count(0), head[1::2].count(0)
    if even + odd > len(head) // 5:
        return ("utf-16-le" if odd > even else "utf-16-be"), True
    # A few damaged lines do not make the whole file something else.
    lines = [line for line in head.split(b"\n") if not line.isascii()]
    good = sum(_is_utf8(line) for line in lines)
    return ("utf-8", False) if good * 2 >= len(lines) else ("cp1252", True)


def _is_utf8(line: bytes) -> bool:
    """Whether the line is UTF-8 so far. The end of the last one may be cut."""
    try:
        codecs.getincrementaldecoder("utf-8")().decode(line)
    except UnicodeDecodeError:
        return False
    return True


def look(file: BinaryIO, encoding: str | None = None) -> Layout:
    """Find out what the file is from its first bytes, not from its name."""
    head = file.read(HEAD)
    file.seek(0)
    if not head.strip():
        raise FileNotReadableError("The file is empty.", next_step="Choose another file.")
    if head.startswith(b"PAR1"):
        return Layout(container=Container.PARQUET)
    for mark, words in _PACKED.items():
        if head.startswith(mark):
            raise FileNotReadableError(
                words, next_step="Unpack it, or save the sheet as CSV, and choose that file."
            )
    guessed = False
    if encoding is None:
        encoding, guessed = _encoding(head)
    try:
        text = codecs.getincrementaldecoder(encoding)("replace").decode(head)
    except LookupError as error:
        raise FileNotReadableError(
            f"The text encoding “{encoding}” is not known.", next_step="Choose another encoding."
        ) from error
    text = text.lstrip("\ufeff").lstrip(_SPACE)
    if text.startswith("["):
        container = Container.JSON_LIST
    elif text.startswith("{"):
        container = Container.JSON_LINES
        first, _, more = text.partition("\n")
        if more and not _is_json(first):
            # Objects that are written over several lines, one after the other.
            with suppress(ValueError):
                json.JSONDecoder().raw_decode(text)
                container = Container.JSON_LIST
    else:
        first = text.partition("\n")[0]
        delimiter = max(",;\t|", key=first.count)
        if delimiter not in first:
            raise FileNotReadableError(
                "The app does not know this kind of file.",
                next_step="Choose a JSON, JSON Lines, CSV or Parquet file. If it is one of "
                "these, choose its text encoding.",
            )
        return Layout(
            container=Container.CSV,
            encoding=encoding,
            encoding_guessed=guessed,
            delimiter=delimiter,
        )
    return Layout(container=container, encoding=encoding, encoding_guessed=guessed)


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def records(file: BinaryIO, layout: Layout) -> Iterator[Record]:
    """Every record of the file, from the start. The file stays open."""
    if layout.container is Container.PARQUET:
        yield from _parquet(file)
        return
    encoding = layout.encoding or "utf-8"
    text = io.TextIOWrapper(
        file,
        encoding,
        # Bytes that are no text stay visible: `_BROKEN` finds them later.
        errors=_MARK,
        newline="" if layout.container is Container.CSV else "\n",
    )
    try:
        match layout.container:
            case Container.CSV:
                yield from _csv(text, layout.delimiter)
            case Container.JSON_LIST:
                yield from _json_list(text)
            case _:
                yield from _json_lines(text)
    finally:
        # Without this, the end of the wrapper would close the file of the caller.
        if not file.closed:
            text.detach()


# Bytes that are no text become a character that no text can have. The usual sign for them,
# U+FFFD, will not do: a text can really have it, for example after another program put it there.
_MARK = "nx_engine.datasets.no_text"
codecs.register_error(_MARK, lambda error: ("\udc80", getattr(error, "end", 0)))
_BROKEN = re.compile("[\ud800-\udfff]")
_NOT_TEXT = "It has bytes that are no text in this encoding."


def _excerpt(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return _BROKEN.sub("\ufffd", text[:_EXCERPT])


def _checked(place: int, value: object, source: object) -> Record:
    if not isinstance(value, dict):
        return Record(
            place=place, problem="It is no object with named fields.", excerpt=_excerpt(source)
        )
    return Record(place=place, value=value, excerpt=_excerpt(source))


def _json_problem(error: Exception) -> str:
    if isinstance(error, json.JSONDecodeError):
        return f"It is no valid JSON: {error.msg}, at character {error.colno}."
    return "It is no valid JSON: it is nested too deeply."


def _json_lines(text: TextIO) -> Iterator[Record]:
    place = 0
    while line := text.readline(LONGEST):
        place += 1
        if len(line) == LONGEST and not line.endswith("\n"):
            start = line
            while line and not line.endswith("\n"):
                line = text.readline(LONGEST)
            yield Record(place=place, problem=_too_long(), excerpt=_excerpt(start))
            continue
        line = line.strip(_SPACE)
        if not line:
            continue
        if not line.isascii() and _BROKEN.search(line):
            yield Record(place=place, problem=_NOT_TEXT, excerpt=_excerpt(line))
            continue
        try:
            value = json.loads(line)
        except (ValueError, RecursionError) as error:
            yield Record(place=place, problem=_json_problem(error), excerpt=_excerpt(line))
            continue
        yield _checked(place, value, line)


def _too_long() -> str:
    return f"It is longer than {LONGEST // (1024 * 1024)} million characters."


def _json_list(text: TextIO) -> Iterator[Record]:
    """The objects of one JSON list, or objects that follow each other without a list."""
    decoder = json.JSONDecoder()
    buffer, at, place = "", 0, 1
    want = _BLOCK
    is_list, is_first, ended = False, True, False
    while True:
        # Go to the start of the next object.
        while at < len(buffer) and (buffer[at] in _SPACE or (buffer[at] == "," and not is_first)):
            place += buffer[at] == "\n"
            at += 1
        if at < len(buffer) and is_first and buffer[at] == "[":
            is_list, is_first = True, False
            at += 1
            continue
        if at < len(buffer) and is_list and buffer[at] == "]":
            return
        error: Exception | None = None
        if at < len(buffer):
            try:
                value, end = decoder.raw_decode(buffer, at)
            except (ValueError, RecursionError) as found:
                error = found
            else:
                source = buffer[at:end]
                if not source.isascii() and _BROKEN.search(source):
                    yield Record(place=place, problem=_NOT_TEXT, excerpt=_excerpt(source))
                else:
                    yield _checked(place, value, source)
                place += source.count("\n")
                at, is_first, want = end, False, _BLOCK
                continue
        # The rest of the object may still be in the file.
        if not ended and len(buffer) - at < LONGEST:
            more = text.read(want)
            ended = not more
            buffer, at, want = buffer[at:] + more, 0, want * 2
            continue
        if error is not None or is_list:
            yield Record(
                place=place,
                problem="The file is damaged from here on, so nothing behind this place could "
                "be read. " + (_json_problem(error) if error else "The list does not end."),
                excerpt=_excerpt(buffer[at : at + _EXCERPT]),
            )
        return


def _csv(text: TextIO, delimiter: str) -> Iterator[Record]:
    csv.field_size_limit(LONGEST)
    # `strict` finds a quotation mark that never ends, which would swallow the rows behind it.
    reader = csv.reader(text, delimiter=delimiter, strict=True)
    header: list[str] | None = None
    while True:
        place = reader.line_num + 1
        try:
            cells = next(reader, None)
        except csv.Error as error:
            yield Record(place=place, problem=f"It is no valid CSV: {error}.")
            continue
        if cells is None:
            return
        if not any(cells):
            continue
        if header is None:
            header = [name.lstrip("\ufeff").strip() for name in cells]
            continue
        if len(cells) != len(header):
            yield Record(
                place=place,
                problem=f"It has {len(cells)} cells, and the first line names {len(header)}.",
                excerpt=_excerpt(delimiter.join(cells)),
            )
        elif any(not c.isascii() and _BROKEN.search(c) for c in cells):
            yield Record(place=place, problem=_NOT_TEXT, excerpt=_excerpt(delimiter.join(cells)))
        else:
            yield _checked(
                place,
                {k: v or None for k, v in zip(header, cells, strict=True)},
                delimiter.join(cells),
            )


def _parquet(file: BinaryIO) -> Iterator[Record]:
    place = 0
    with _damage_named():
        for batch in pq.ParquetFile(file).iter_batches(batch_size=1000):
            for value in batch.to_pylist():
                place += 1
                yield _checked(place, value, value)


def parquet_rows(file: BinaryIO) -> int:
    """How many rows a Parquet file has. It says so at its end."""
    with _damage_named():
        rows: int = pq.read_metadata(file).num_rows
    file.seek(0)
    return rows


@contextmanager
def _damage_named() -> Iterator[None]:
    try:
        yield
    except (pa.ArrowException, OSError) as error:
        raise FileNotReadableError(
            f"The Parquet file is damaged: {str(error).splitlines()[0]}",
            next_step="Save it again, and choose the new file.",
        ) from error

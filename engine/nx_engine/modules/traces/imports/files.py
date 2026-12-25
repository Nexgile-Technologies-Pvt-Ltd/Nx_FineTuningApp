"""Opens a file with traces, in memory only, because personal data is in it."""

from __future__ import annotations

import csv
import gzip
import io
import json
import zlib
from collections.abc import Iterator, Mapping
from typing import Any

from nx_engine.contracts.traces import TracesError

MAX_BYTES = 100_000_000
MAX_UNPACKED = 200_000_000
_STEP = 1_000_000
_FIELD_LIMIT = 50_000_000


class NotAnImportError(TracesError):
    """The file cannot be read as traces. The sentence never quotes a value of it."""

    code = "traces.file_not_readable"
    next_step = "Export the traces again as JSON or JSON Lines, then choose that file."


class FileTooLargeError(NotAnImportError):
    code = "traces.file_too_large"
    status = 413
    next_step = "Export a shorter time into each file, then import them one after the other."


def unpack(data: bytes) -> bytes:
    if data[:2] == b"\x1f\x8b":
        return _gunzip(data)
    if data[:4] == b"PAR1":
        raise NotAnImportError("This is a Parquet file, which the app cannot read.")
    if data[:2] == b"PK":
        raise NotAnImportError(
            "This is a ZIP file.", next_step="Unpack it first, then choose the file inside."
        )
    return data


def _gunzip(data: bytes) -> bytes:
    parts, size = [], 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as file:
            while part := file.read(_STEP):
                size += len(part)
                if size > MAX_UNPACKED:
                    raise FileTooLargeError(
                        f"Unpacked, this file has more than {MAX_UNPACKED // _STEP} MB."
                    )
                parts.append(part)
    except (OSError, EOFError, zlib.error):
        raise NotAnImportError("This GZIP file is damaged or not complete.") from None
    return b"".join(parts)


def objects(data: bytes) -> Iterator[Mapping[str, Any]]:
    """Each object of a JSON list, of JSON Lines or of a table, one after the other."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise NotAnImportError("This is not a text file in UTF-8.") from None
    start = len(text) - len(text.lstrip())
    if start == len(text):
        raise NotAnImportError("This file is empty.")
    if text[start] == "[":
        found = _json(text)
    elif text[start] == "{":
        found = _object_or_lines(text, start)
    else:
        found = _table(text)
    for number, item in enumerate(found, 1):
        if not isinstance(item, Mapping):
            raise NotAnImportError(f"Entry {number:,} of this file is not an object.")
        yield item


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise NotAnImportError(
            f"The JSON is not complete or damaged in line {error.lineno:,}."
        ) from None
    except RecursionError:
        raise NotAnImportError("The JSON is nested too deeply.") from None


def _object_or_lines(text: str, start: int) -> Iterator[Any]:
    try:
        first, end = json.JSONDecoder().raw_decode(text, start)
    except (json.JSONDecodeError, RecursionError):
        yield from [_json(text)]  # raises, with the number of the line
        return
    if not text[end:].strip():
        yield first
        return
    for number, line in enumerate(io.StringIO(text), 1):
        if not line.strip():
            continue
        try:
            yield json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            raise NotAnImportError(f"Line {number:,} of this file is not valid JSON.") from None


def _table(text: str) -> Iterator[Mapping[str, Any]]:
    before = csv.field_size_limit(_FIELD_LIMIT)
    try:
        yield from (
            {str(name): value for name, value in row.items() if name is not None}
            for row in csv.DictReader(io.StringIO(text, newline=""))
        )
    except csv.Error:
        raise NotAnImportError("This table cannot be read.") from None
    finally:
        csv.field_size_limit(before)

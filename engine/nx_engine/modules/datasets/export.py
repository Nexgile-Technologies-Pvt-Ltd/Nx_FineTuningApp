"""Write rows in the usual formats (DAT-13).

`rows` and `parquet` keep every field. The others keep what a model learns from, in the
shape that other programs read. A row that a format cannot hold stops the export with the
reason, so nothing is lost without a word. Links to the descriptions of the formats:
docs/decisions/E11.9.md
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import batched
from typing import Any, BinaryIO

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from nx_engine.contracts.datasets import (
    Citation,
    DatasetRow,
    ExportFormat,
    FormatNotPossibleError,
    Message,
    Preference,
    RowKind,
    RowPurpose,
    TeacherRecord,
)
from nx_engine.modules.datasets.shapes import ShapeSettings, read


@dataclass(frozen=True, slots=True)
class FileKind:
    ending: str
    media_type: str


FILE_KINDS = {
    ExportFormat.PARQUET: FileKind("parquet", "application/vnd.apache.parquet"),
    ExportFormat.CSV: FileKind("csv", "text/csv; charset=utf-8"),
}
JSON_LINES = FileKind("jsonl", "application/x-ndjson")

# How the file store calls what this module wrote, and what a user gave it to read.
EXPORTED = "datasets"
UPLOADED = "imports"

CSV_HEADER = (
    "question",
    "answer",
    "worse_answer",
    "system",
    "category",
    "side",
    "made_up",
    "document",
    "teacher",
    "why_better",
)
# Tables from before this column was there are read in the same way.
CSV_NEW = frozenset({"why_better"})


def message_json(message: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.name is not None:
        out["name"] = message.name
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": c.arguments},
            }
            for c in message.tool_calls
        ]
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    if not message.learn:
        out["weight"] = 0
    return out


def _fields(record: Citation | TeacherRecord) -> dict[str, Any]:
    return {name: getattr(record, name) for name in type(record).__slots__}


def _preference(said: Preference | None) -> dict[str, Any] | None:
    if said is None:
        return None
    return {
        "reason": said.reason,
        "mistake": said.mistake,
        "harmful": said.harmful,
        "rejected_teacher": None
        if said.rejected_teacher is None
        else _fields(said.rejected_teacher),
    }


def _full(row: DatasetRow) -> dict[str, Any]:
    return {
        # The place in the version. Sort all files of an export by it to get the version's order.
        "position": row.position,
        "row_id": row.row_id,
        "kind": row.kind.value,
        "messages": [message_json(m) for m in row.messages],
        "chosen": [message_json(m) for m in row.chosen],
        "rejected": [message_json(m) for m in row.rejected],
        "category": row.category,
        "split": row.split.value,
        "origin": row.origin.value,
        "purpose": row.purpose.value,
        "synthetic": row.synthetic,
        "citations": [_fields(c) for c in row.citations],
        "teacher": None if row.teacher is None else _fields(row.teacher),
        "written_by": row.written_by,
        "written_at": None if row.written_at is None else row.written_at.isoformat(),
        "check": row.check.value,
        "review": row.review.value,
        "content_digest": row.content_digest,
        "preference": _preference(row.preference),
    }


def _with_tools(row: DatasetRow, out: dict[str, Any]) -> dict[str, Any]:
    if row.tools is not None:
        out["tools"] = json.loads(row.tools)
    return out


# Formats with a place for one instruction, questions and answers, and nothing else


@dataclass(frozen=True, slots=True)
class _Plain:
    system: str | None
    # Each question with its answer. The last answer is None in a preference row.
    turns: list[tuple[str, str | None]]


_NAMES = {
    ExportFormat.ALPACA: "The Alpaca format",
    ExportFormat.SHAREGPT: "The ShareGPT format",
    ExportFormat.CSV: "A CSV table",
}


def _not_possible(row: DatasetRow, format: ExportFormat, why: str) -> FormatNotPossibleError:
    better = "preference" if row.kind is RowKind.PREFERENCE else "chat"
    return FormatNotPossibleError(
        f"{_NAMES[format]} cannot hold row {row.position + 1:,}: {why}.",
        next_step=f"Export it in the {better} format, or as rows, which keep everything.",
    )


def _require_answer(row: DatasetRow) -> None:
    """Whoever reads the row later would take it for one that lost its answer."""
    if row.purpose is RowPurpose.QUESTION:
        raise FormatNotPossibleError(
            f"Row {row.position + 1:,} is only a question, and this format needs an answer in "
            "every row.",
            next_step="Export it as rows, which keep everything.",
        )


def _plain(row: DatasetRow, format: ExportFormat) -> _Plain:
    """The conversation as questions and answers, or an error that says what does not fit."""
    messages = [*row.messages, *row.chosen, *row.rejected]
    if row.tools is not None or any(m.tool_calls or m.role == "tool" for m in messages):
        raise _not_possible(row, format, "it uses tools")
    if any(not m.learn or m.name is not None for m in messages):
        raise _not_possible(row, format, "a message has a name, or is there only as context")
    if row.kind is RowKind.PREFERENCE and (len(row.chosen) != 1 or len(row.rejected) != 1):
        raise _not_possible(row, format, "one of its answers has several messages")
    rest = list(row.messages)
    system = rest.pop(0).content if rest and rest[0].role == "system" else None
    turns: list[tuple[str, str | None]] = []
    for part in batched(rest, 2):
        roles = [m.role for m in part]
        is_open = row.kind is RowKind.PREFERENCE and len(turns) == len(rest) // 2
        if roles != (["user"] if is_open else ["user", "assistant"]):
            raise _not_possible(row, format, "questions and answers do not take turns")
        turns.append((part[0].content or "", None if is_open else part[1].content or ""))
    if row.kind is RowKind.PREFERENCE and (not turns or turns[-1][1] is not None):
        raise _not_possible(row, format, "it does not end with a question")
    return _Plain(system, turns)


def _alpaca(row: DatasetRow) -> dict[str, Any]:
    plain = _plain(row, ExportFormat.ALPACA)
    question, answer = plain.turns[-1]
    out: dict[str, Any] = {"instruction": question, "input": ""}
    if row.kind is RowKind.PREFERENCE:
        out |= {"chosen": row.chosen[0].content, "rejected": row.rejected[0].content}
    else:
        out["output"] = answer
    if plain.system is not None:
        out["system"] = plain.system
    if plain.turns[:-1]:
        out["history"] = [list(turn) for turn in plain.turns[:-1]]
    return out


def _sharegpt(row: DatasetRow) -> dict[str, Any]:
    if row.tools is not None or any(m.tool_calls or m.role == "tool" for m in row.messages):
        return _sharegpt_with_tools(row)
    plain = _plain(row, ExportFormat.SHAREGPT)
    out: dict[str, Any] = {
        "conversations": [
            {"from": name, "value": text}
            for turn in plain.turns
            for name, text in zip(("human", "gpt"), turn, strict=True)
            if text is not None
        ]
    }
    if row.kind is RowKind.PREFERENCE:
        out["chosen"] = {"from": "gpt", "value": row.chosen[0].content}
        out["rejected"] = {"from": "gpt", "value": row.rejected[0].content}
    if plain.system is not None:
        out["system"] = plain.system
    return out


_SPEAKERS = {"user": "human", "assistant": "gpt", "tool": "observation"}


def _sharegpt_with_tools(row: DatasetRow) -> dict[str, Any]:
    """Calls are JSON text in ShareGPT, without IDs. The row is refused when that loses anything."""
    messages = list(row.messages)
    system = messages.pop(0).content if messages and messages[0].role == "system" else None
    turns: list[dict[str, str | None]] = []
    for message in messages:
        if message.tool_calls:
            calls = [
                {"name": c.name, "arguments": as_json(c.arguments)} for c in message.tool_calls
            ]
            text = json.dumps(calls[0] if len(calls) == 1 else calls, ensure_ascii=False)
            turns.append({"from": "function_call", "value": text})
        else:
            speaker = _SPEAKERS.get(message.role, message.role)
            turns.append({"from": speaker, "value": message.content})
    out: dict[str, Any] = {"conversations": turns}
    if system is not None:
        out["system"] = system
    if row.tools is not None:
        out["tools"] = row.tools
    back = read(out, ShapeSettings()).row
    if (
        row.kind is not RowKind.CHAT
        or back is None
        or back.messages != row.messages
        or as_json(back.tools) != as_json(row.tools)
    ):
        raise _not_possible(row, ExportFormat.SHAREGPT, "it uses tools in a way that has no place")
    return out


def as_json(text: str | None) -> Any:
    """The value of a JSON text, or the text itself when it is none."""
    try:
        return None if text is None else json.loads(text)
    except ValueError:
        return text


# A spreadsheet runs a cell that starts like this as a formula. The mark ' makes it a text.
# https://owasp.org/www-community/attacks/CSV_Injection
_FORMULA = re.compile(r"'*[=+\-@\t\r]")


def protect(cell: str) -> str:
    return "'" + cell if _FORMULA.match(cell) else cell


def unprotect(cell: str) -> str:
    """Take back what `protect` did, so that an import gives the same text."""
    return cell[1:] if cell.startswith("'") and _FORMULA.match(cell) else cell


def _cells(row: DatasetRow) -> list[str]:
    _require_answer(row)
    plain = _plain(row, ExportFormat.CSV)
    if len(plain.turns) != 1:
        raise _not_possible(row, ExportFormat.CSV, "it has several questions")
    question, answer = plain.turns[0]
    if row.kind is RowKind.PREFERENCE:
        answer = row.chosen[0].content
    return [
        protect(cell or "")
        for cell in (
            question,
            answer,
            row.rejected[0].content if row.rejected else None,
            plain.system,
            row.category,
            row.split.value,
            "yes" if row.synthetic else "no",
            ", ".join(dict.fromkeys(c.document_name for c in row.citations)),
            None if row.teacher is None else row.teacher.model_id,
            None if row.preference is None else row.preference.reason,
        )
    ]


def _record(row: DatasetRow, format: ExportFormat) -> dict[str, Any]:
    if format is not ExportFormat.ROWS:
        _require_answer(row)
    match format:
        case ExportFormat.ROWS:
            return _with_tools(row, _full(row))
        case ExportFormat.ALPACA:
            return _alpaca(row)
        case ExportFormat.SHAREGPT:
            return _sharegpt(row)
        case ExportFormat.CHAT:
            if row.kind is not RowKind.CHAT:
                raise FormatNotPossibleError(
                    "The chat format holds one answer for each prompt, and this dataset has "
                    "rows with a better and a worse answer.",
                    next_step="Export it in the preference format.",
                )
            return _with_tools(row, {"messages": [message_json(m) for m in row.messages]})
        case ExportFormat.PREFERENCE:
            if row.kind is not RowKind.PREFERENCE:
                raise FormatNotPossibleError(
                    "The preference format needs a better and a worse answer for each prompt, "
                    "and this dataset has rows with one answer.",
                    next_step="Export it in the chat format.",
                )
            return _with_tools(
                row,
                {
                    "prompt": [message_json(m) for m in row.messages],
                    "chosen": [message_json(m) for m in row.chosen],
                    "rejected": [message_json(m) for m in row.rejected],
                },
            )
        case _:
            raise ValueError(f"{format} is not written as JSON")


def jsonl_lines(rows: Iterable[DatasetRow], format: ExportFormat) -> Iterator[bytes]:
    """Yield one UTF-8 line for each row."""
    for row in rows:
        record = _record(row, format)
        try:
            line = json.dumps(record, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            # A broken character that UTF-8 cannot hold. As a JSON escape it survives.
            line = json.dumps(record).encode("ascii")
        yield line + b"\n"


_TEXT = pa.string()
_MESSAGES = pa.list_(
    pa.struct(
        [
            ("role", _TEXT),
            ("content", _TEXT),
            ("name", _TEXT),
            (
                "tool_calls",
                pa.list_(
                    pa.struct(
                        [
                            ("id", _TEXT),
                            ("type", _TEXT),
                            ("function", pa.struct([("name", _TEXT), ("arguments", _TEXT)])),
                        ]
                    )
                ),
            ),
            ("tool_call_id", _TEXT),
            ("weight", pa.int8()),
        ]
    )
)
_MODEL = pa.struct([(n, _TEXT) for n in TeacherRecord.__slots__])
_WIDE = {
    "position": pa.int64(),
    "page": pa.int32(),
    "last_page": pa.int32(),
    "synthetic": pa.bool_(),
}
_SCHEMA = pa.schema(
    [
        ("position", pa.int64()),
        ("row_id", _TEXT),
        ("kind", _TEXT),
        ("messages", _MESSAGES),
        ("chosen", _MESSAGES),
        ("rejected", _MESSAGES),
        # JSON text, because each tool has fields of its own.
        ("tools", _TEXT),
        ("category", _TEXT),
        ("split", _TEXT),
        ("origin", _TEXT),
        ("purpose", _TEXT),
        ("synthetic", pa.bool_()),
        (
            "citations",
            pa.list_(pa.struct([(n, _WIDE.get(n, _TEXT)) for n in Citation.__slots__])),
        ),
        ("teacher", _MODEL),
        ("written_by", _TEXT),
        ("written_at", _TEXT),
        ("check", _TEXT),
        ("review", _TEXT),
        ("content_digest", _TEXT),
        (
            "preference",
            pa.struct(
                [
                    ("reason", _TEXT),
                    ("mistake", _TEXT),
                    ("harmful", pa.bool_()),
                    ("rejected_teacher", _MODEL),
                ]
            ),
        ),
    ]
)


def _broken_character(row_text: str) -> FormatNotPossibleError:
    return FormatNotPossibleError(
        f"This format cannot hold a broken character that a row has: {row_text}.",
        next_step="Export it as rows, or edit the row.",
    )


def write(rows: Iterable[DatasetRow], format: ExportFormat, file: BinaryIO) -> None:
    """Write all rows to a file, without keeping them in memory."""
    if format is ExportFormat.PARQUET:
        with pq.ParquetWriter(file, _SCHEMA, compression="zstd") as writer:
            for part in batched(rows, 5000):
                records = [_full(row) | {"tools": row.tools} for row in part]
                try:
                    table = pa.Table.from_pylist(records, schema=_SCHEMA)
                except UnicodeEncodeError as error:
                    raise _broken_character(str(error.reason)) from error
                writer.write_table(table)
        return
    if format is ExportFormat.CSV:
        # With the mark at the start, Excel reads the file as UTF-8.
        text = io.TextIOWrapper(file, "utf-8-sig", newline="", write_through=True)
        table_writer = csv.writer(text)
        table_writer.writerow(CSV_HEADER)
        try:
            table_writer.writerows(_cells(row) for row in rows)
        except UnicodeEncodeError as error:
            raise _broken_character(error.reason) from error
        text.flush()
        text.detach()
        return
    for line in jsonl_lines(rows, format):
        file.write(line)

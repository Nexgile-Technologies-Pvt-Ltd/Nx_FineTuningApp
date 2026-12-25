"""Write rows as JSON lines.

`rows` keeps every field. `chat` and `preference` follow the shapes that OpenAI and TRL
read: https://huggingface.co/docs/trl/dataset_formats
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from typing import Any

from nx_engine.contracts.datasets import (
    DatasetRow,
    ExportFormat,
    FormatNotPossibleError,
    Message,
    RowKind,
)

SUPPORTED = (ExportFormat.ROWS, ExportFormat.CHAT, ExportFormat.PREFERENCE)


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
    return out


def _with_tools(row: DatasetRow, out: dict[str, Any]) -> dict[str, Any]:
    if row.tools is not None:
        out["tools"] = json.loads(row.tools)
    return out


def _full(row: DatasetRow) -> dict[str, Any]:
    out: dict[str, Any] = {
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
        "citations": [
            {
                "chunk_id": c.chunk_id,
                "chunk_digest": c.chunk_digest,
                "document_id": c.document_id,
                "document_name": c.document_name,
                "document_version": c.document_version,
                "document_digest": c.document_digest,
                "folder": c.folder,
                "page": c.page,
                "heading": c.heading,
            }
            for c in row.citations
        ],
        "teacher": None
        if row.teacher is None
        else {
            "model_id": row.teacher.model_id,
            "provider": row.teacher.provider,
            "terms_version": row.teacher.terms_version,
            "prompt_version": row.teacher.prompt_version,
            "approver": row.teacher.approver,
            "model_version": row.teacher.model_version,
            "terms_name": row.teacher.terms_name,
            "approval_id": row.teacher.approval_id,
        },
        "written_by": row.written_by,
        "written_at": None if row.written_at is None else row.written_at.isoformat(),
        "check": row.check.value,
        "review": row.review.value,
        "content_digest": row.content_digest,
    }
    return _with_tools(row, out)


def _record(row: DatasetRow, format: ExportFormat) -> dict[str, Any]:
    if format is ExportFormat.ROWS:
        return _full(row)
    if format is ExportFormat.CHAT:
        if row.kind is not RowKind.CHAT:
            raise FormatNotPossibleError(
                "The chat format holds one answer for each prompt, and this dataset has "
                "rows with a better and a worse answer.",
                next_step="Export it in the preference format.",
            )
        return _with_tools(row, {"messages": [message_json(m) for m in row.messages]})
    if format is ExportFormat.PREFERENCE:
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
    raise FormatNotPossibleError(
        f"This version of the app cannot write the format “{format.value}” yet.",
        next_step="Choose rows, chat or preference.",
    )


def jsonl_lines(rows: Iterable[DatasetRow], format: ExportFormat) -> Iterator[bytes]:
    """Yield one UTF-8 line for each row."""
    for row in rows:
        yield json.dumps(_record(row, format), ensure_ascii=False).encode("utf-8") + b"\n"

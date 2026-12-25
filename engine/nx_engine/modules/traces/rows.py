"""Makes a training row out of a stored request and its better answer."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

from nx_engine.contracts.datasets import (
    Message,
    NewRow,
    Preference,
    RowKind,
    RowOrigin,
    TeacherRecord,
    ToolCall,
)
from nx_engine.contracts.traces import PartKind, TraceMessage
from nx_engine.modules.traces.better import BetterWriter
from nx_engine.modules.traces.models import BetterRow, TraceRow
from nx_engine.modules.traces.shape import from_row

_READABLE = frozenset({PartKind.TEXT, PartKind.TOOL_CALL, PartKind.TOOL_RESULT})


def row_of(trace: TraceRow, better: BetterRow, kind: RowKind) -> NewRow | None:
    """None when no row can be made of it: something in it is no text, or for a pair there is no
    answer to compare with."""
    messages = list(_messages([from_row(it) for it in trace.messages]))
    if not messages or messages[-1].role == "assistant" or not _is_readable(trace):
        return None
    new = Message(role="assistant", content=better.text)
    is_pair = kind is RowKind.PREFERENCE
    first = list(_messages([from_row(trace.answer)])) if trace.answer is not None else []
    if is_pair and (len(first) != 1 or first[0].content == new.content):
        return None
    is_teacher = better.writer == BetterWriter.TEACHER
    return NewRow(
        kind=kind,
        messages=tuple(messages) if is_pair else (*messages, new),
        chosen=(new,) if is_pair else (),
        rejected=tuple(first) if is_pair else (),
        tools=json.dumps(trace.tools, ensure_ascii=False) if trace.tools else None,
        category=trace.task,
        origin=RowOrigin.TEACHER if is_teacher else RowOrigin.PERSON,
        teacher=TeacherRecord(**better.teacher) if better.teacher else None,
        written_by=None if is_teacher else better.written_by,
        preference=Preference(reason=better.reason) if is_pair else None,
        trace_id=trace.id,
    )


def _is_readable(trace: TraceRow) -> bool:
    return all(
        part.kind in _READABLE
        for message in map(from_row, trace.messages)
        for part in message.parts
    )


def _messages(said: Sequence[TraceMessage]) -> Iterator[Message]:
    for message in said:
        # Some tools write the results of a call into the message of the user.
        for part in message.parts:
            if part.kind is PartKind.TOOL_RESULT:
                yield Message(
                    role="tool",
                    content=part.text,
                    name=part.name or None,
                    tool_call_id=part.call_id or None,
                )
        calls = tuple(
            ToolCall(id=part.call_id, name=part.name, arguments=part.text)
            for part in message.parts
            if part.kind is PartKind.TOOL_CALL
        )
        if message.text or calls:
            yield Message(
                role=message.role,
                content=message.text or None,
                tool_calls=calls,
                # What the agent said before is only context: nobody has looked at it.
                learn=message.role != "assistant",
            )

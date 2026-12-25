"""Turn messages into the JSON text that the database keeps, and back."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from nx_engine.contracts.datasets import Message, ToolCall


def message_record(message: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.name is not None:
        out["name"] = message.name
    if message.tool_calls:
        out["tool_calls"] = [[c.id, c.name, c.arguments] for c in message.tool_calls]
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    if not message.learn:
        out["learn"] = False
    return out


def encode(messages: Sequence[Message]) -> str:
    records = [message_record(m) for m in messages]
    text = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        # A broken character that UTF-8 cannot hold. As a JSON escape it survives.
        text = json.dumps(records, separators=(",", ":"))
    return text


def decode(text: str | None) -> tuple[Message, ...]:
    if text is None:
        return ()
    return tuple(
        Message(
            role=m["role"],
            content=m["content"],
            name=m.get("name"),
            tool_calls=tuple(
                ToolCall(id=c[0], name=c[1], arguments=c[2]) for c in m.get("tool_calls", ())
            ),
            tool_call_id=m.get("tool_call_id"),
            learn=m.get("learn", True),
        )
        for m in json.loads(text)
    )


_HALF = re.compile("[\ud800-\udfff]")


def mended(value: Any) -> Any:
    """The same text, or the same JSON data, with U+FFFD for each half of a character.

    JSON can hold such halves, and a text column cannot. Messages do not need this, see `encode`.
    """
    if isinstance(value, str):
        return value if value.isascii() else _HALF.sub("\ufffd", value)
    if isinstance(value, list | tuple):
        return [mended(item) for item in value]
    if isinstance(value, dict):
        return {name: mended(item) for name, item in value.items()}
    return value


def questions(messages: Sequence[Message]) -> list[str]:
    """What the user asks, one text for each turn."""
    return [m.content for m in messages if m.role == "user" and m.content]

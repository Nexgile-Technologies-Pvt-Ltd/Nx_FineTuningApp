"""Finds the messages in what a program noted as its input and its output.

Langfuse and Braintrust keep whatever the program gave them, so the same field can hold a text,
the messages of OpenAI, those of Anthropic, a whole request, or JSON in a text.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from nx_engine.contracts.traces import TraceMessage
from nx_engine.modules.traces.shape import (
    NotReadableError,
    Said,
    as_json,
    message_of,
)

_ITEMS_OF_THE_MODEL = {"function_call", "reasoning"}
_ITEMS_OF_TOOLS = {"function_call_output"}
_LONGEST = ("messages", "input", "contents")


@dataclass(frozen=True, slots=True)
class Heard:
    said: Said
    finish_reason: str | None


def hear(given: object, answered: object) -> Heard:
    """Raises NotReadableError when there is no question at all."""
    given, answered = parsed(given), parsed(answered)
    messages = _messages(given)
    if not messages:
        raise NotReadableError("There is no question in this entry.")
    answer, finish_reason = _answer(answered)
    tools = given.get("tools") if isinstance(given, Mapping) else None
    kept = tuple(it for it in tools if isinstance(it, Mapping)) if isinstance(tools, list) else ()
    return Heard(Said(messages, answer, kept), finish_reason)


def parsed(value: object) -> object:
    """JSON in a text, as tables and OpenTelemetry have it."""
    if isinstance(value, str) and value.lstrip()[:1] in ("[", "{", '"'):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, RecursionError):
            return value
    return value


def _messages(value: object) -> tuple[TraceMessage, ...]:
    if value is None or value in ("", [], {}):
        return ()
    if isinstance(value, Mapping):
        if "role" in value:
            return (message_of(value, "user"),)
        for name in _LONGEST:
            if isinstance(value.get(name), list | str) and value[name]:
                orders = value.get("system", value.get("instructions"))
                before = (message_of({"content": orders}, "system"),) if orders else ()
                return (*before, *_messages(value[name]))
        texts = [it for it in value.values() if isinstance(it, str) and it]
        if len(value) == 1 and texts:
            return (message_of(texts[0], "user"),)
        return (message_of(as_json(value), "user"),)
    if isinstance(value, list):
        if len(value) == 1 and isinstance(value[0], list):
            return _messages(value[0])  # one conversation of a batch
        return tuple(_item(it) for it in value)
    return (message_of(value if isinstance(value, str) else as_json(value), "user"),)


def _item(value: object) -> TraceMessage:
    if not isinstance(value, Mapping) or "role" in value:
        return message_of(value, "user")
    kind = str(value.get("type") or "")
    if kind in _ITEMS_OF_THE_MODEL:
        return message_of({"content": [value]}, "assistant")
    if kind in _ITEMS_OF_TOOLS:
        return message_of({"content": [value]}, "user")
    if kind in {"human", "ai", "system", "tool"}:
        return message_of({**value, "role": kind}, "user")
    if "content" in value or "parts" in value:
        return message_of(value, "user")
    return message_of({"content": [value]}, "user")


def _answer(value: object) -> tuple[TraceMessage | None, str | None]:
    if value is None or value in ("", [], {}):
        return None, None
    if isinstance(value, Mapping):
        choices = value.get("choices")
        if isinstance(choices, list) and choices:
            return _answer(choices)
        reason = value.get("finish_reason") or value.get("stop_reason")
        reason = str(reason) if reason else None
        for name in ("message", "output"):
            if isinstance(value.get(name), Mapping | list):
                answer, inner = _answer(value[name])
                return answer, reason or inner
        if {"role", "content", "parts", "tool_calls"} & value.keys():
            return message_of({**value, "role": "assistant"}, "assistant"), reason
        texts = [it for it in value.values() if isinstance(it, str) and it]
        text = texts[0] if len(value) == 1 and texts else as_json(value)
        return message_of(text, "assistant"), reason
    if isinstance(value, list):
        first = value[0]
        # The first of several answers to choose from, or the only message.
        if isinstance(first, Mapping) and (
            {"message", "parts"} & first.keys() or ("role" in first and len(value) == 1)
        ):
            return _answer(first)
        return _joined(value), None
    return message_of(value if isinstance(value, str) else as_json(value), "assistant"), None


def _joined(items: Sequence[Any]) -> TraceMessage:
    """Several pieces of one answer, such as the items of the Responses format of OpenAI."""
    parts = [part for item in items for part in _item_of_answer(item).parts]
    return TraceMessage(role="assistant", parts=tuple(parts))


def _item_of_answer(item: object) -> TraceMessage:
    if isinstance(item, Mapping) and not {"role", "content", "parts"} & item.keys():
        return message_of({"content": [item]}, "assistant")
    return message_of(item, "assistant")

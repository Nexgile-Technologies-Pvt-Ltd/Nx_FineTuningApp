"""One shape for the messages of a trace, whatever tool wrote them down.

``from_openai`` reads the format of OpenAI, which the gateway speaks. The parts of a message are
read in the ways of OpenAI, Anthropic and OpenTelemetry, because the files of other tools hold
what the program sent at that time. The result still holds personal data. ``texts_of`` gives every text in
it, and ``with_texts`` puts the cleaned ones back, so no text can be forgotten on the way.

Images, audio and files are not kept, because nobody can find personal data in them here. Only
the kind stays, so that a person sees that there was something.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from nx_engine.contracts.traces import Part, PartKind, TraceMessage

ROLES = frozenset({"system", "user", "assistant", "tool"})
_ROLE_NAMES = {
    "developer": "system",
    "function": "tool",
    "human": "user",
    "ai": "assistant",
    "model": "assistant",
}
_TEXT_PARTS = frozenset({"text", "input_text", "output_text", "refusal"})
_KINDS = {
    "image_url": PartKind.IMAGE,
    "input_image": PartKind.IMAGE,
    "image": PartKind.IMAGE,
    "input_audio": PartKind.AUDIO,
    "audio": PartKind.AUDIO,
    "file": PartKind.FILE,
    "input_file": PartKind.FILE,
    "document": PartKind.FILE,
}
_CALLS = frozenset({"tool_call", "tool_use", "function_call"})
_RESULTS = frozenset({"tool_call_response", "tool_result", "function_call_output"})
MOST_DEPTH = 60


class NotReadableError(ValueError):
    """It does not look like messages. The sentence never quotes what is in it."""


@dataclass(frozen=True, slots=True)
class Said:
    """The messages of a request, its answer, and the tools that the model could call."""

    messages: tuple[TraceMessage, ...]
    answer: TraceMessage | None = None
    tools: tuple[Mapping[str, Any], ...] = field(default=())


def from_openai(request: Mapping[str, Any], answer: Mapping[str, Any] | None) -> Said:
    return Said(
        messages_of(request.get("messages")),
        message_of(answer, "assistant") if answer is not None else None,
        tuple(tool for tool in _objects(request.get("tools")) + _objects(request.get("functions"))),
    )


def messages_of(value: object) -> tuple[TraceMessage, ...]:
    if isinstance(value, str):
        return (TraceMessage(role="user", parts=(_text(value),)),)
    if not isinstance(value, list) or not value:
        raise NotReadableError("The request has no messages.")
    return tuple(message_of(item, "user") for item in value)


def message_of(value: object, usual_role: str) -> TraceMessage:
    if isinstance(value, str):
        return TraceMessage(role=usual_role, parts=(_text(value),))
    if not isinstance(value, Mapping):
        raise NotReadableError("A message is neither a text nor an object.")
    role = str(value.get("role") or usual_role).lower()
    role = _ROLE_NAMES.get(role, role)
    if role not in ROLES:
        raise NotReadableError("A message has a role that the app does not know.")
    content = value.get("content", value.get("parts"))
    parts: list[Part]
    if role == "tool" and "parts" not in value:
        result = content if isinstance(content, str) else as_json(content)
        call_id = str(value.get("tool_call_id") or "")
        name = str(value.get("name") or "")
        parts = [Part(kind=PartKind.TOOL_RESULT, text=result, name=name, call_id=call_id)]
    else:
        parts = list(_parts(content))
        if isinstance(refusal := value.get("refusal"), str) and refusal:
            parts.append(_text(refusal))
    if value.get("audio"):
        parts.append(Part(kind=PartKind.AUDIO))
    parts += [_call(call) for call in _objects(value.get("tool_calls"))]
    if isinstance(old := value.get("function_call"), Mapping):
        parts.append(_call({"function": old}))
    if role == "user" and parts and all(it.kind is PartKind.TOOL_RESULT for it in parts):
        role = "tool"
    return TraceMessage(role=role, parts=tuple(parts))


def _parts(content: object) -> Iterator[Part]:
    if content is None or content == "":
        return
    if isinstance(content, str):
        yield _text(content)
        return
    for item in content if isinstance(content, list) else [content]:
        if isinstance(item, str):
            yield _text(item)
            continue
        if not isinstance(item, Mapping):
            raise NotReadableError("A part of a message is neither a text nor an object.")
        kind = str(item.get("type") or "")
        said = item.get("text", item.get("refusal", item.get("content")))
        if (kind in _TEXT_PARTS or not kind) and isinstance(said, str):
            yield _text(said)
        elif kind in _CALLS:
            yield _call(item)
        elif kind in _RESULTS:
            yield _result(item)
        else:
            yield Part(kind=_KINDS.get(str(item.get("modality") or kind), PartKind.OTHER))


def _text(text: str) -> Part:
    return Part(kind=PartKind.TEXT, text=text)


def _call(call: Mapping[str, Any]) -> Part:
    function = call.get("function")
    described = function if isinstance(function, Mapping) else call
    arguments = described.get("arguments", described.get("input"))
    return Part(
        kind=PartKind.TOOL_CALL,
        name=str(described.get("name") or ""),
        text=arguments if isinstance(arguments, str) else as_json(arguments),
        call_id=str(call.get("call_id") or call.get("id") or ""),
    )


def _result(item: Mapping[str, Any]) -> Part:
    names = ("result", "response", "output", "content")
    said = next((item[name] for name in names if item.get(name) is not None), None)
    call_id = item.get("tool_use_id") or item.get("call_id") or item.get("id") or ""
    return Part(
        kind=PartKind.TOOL_RESULT,
        text=said if isinstance(said, str) else as_json(said),
        name=str(item.get("name") or ""),
        call_id=str(call_id),
    )


def _objects(value: object) -> tuple[Mapping[str, Any], ...]:
    items = value if isinstance(value, list) else ()
    return tuple(item for item in items if isinstance(item, Mapping))


def as_json(value: object) -> str:
    return "" if value is None else json.dumps(value, ensure_ascii=False)


def only_texts(said: Said) -> bool:
    messages = (*said.messages, said.answer) if said.answer is not None else said.messages
    return all(part.kind is PartKind.TEXT for message in messages for part in message.parts)


def said_by_user(messages: Iterable[TraceMessage]) -> list[str]:
    texts = (it.text for it in messages if it.role == "user")
    return [text for text in texts if text]


# --- All texts out, and back in -------------------------------------------------


def texts_of(said: Said) -> list[str]:
    """Every text of it, in a fixed order. Also the arguments and results of tools value by
    value, because a quote or an escape in JSON can hide a name."""
    found: list[str] = []

    def note(text: str) -> str:
        found.append(text)
        return text

    _rebuild(said, note)
    return found


def with_texts(said: Said, texts: Sequence[str]) -> Said:
    """The same with other texts, in the order of ``texts_of``."""
    given = iter(texts)
    result = _rebuild(said, lambda text: next(given))
    if next(given, None) is not None:
        raise ValueError("there are more texts than places")
    return result


def _rebuild(said: Said, change: Callable[[str], str]) -> Said:
    return Said(
        tuple(_message(message, change) for message in said.messages),
        _message(said.answer, change) if said.answer is not None else None,
        tuple(_values(tool, change, 0) for tool in said.tools),
    )


def _message(message: TraceMessage, change: Callable[[str], str]) -> TraceMessage:
    return replace(message, parts=tuple(_part(part, change) for part in message.parts))


def _part(part: Part, change: Callable[[str], str]) -> Part:
    if part.kind is PartKind.TEXT:
        return replace(part, text=change(part.text))
    if part.kind not in {PartKind.TOOL_CALL, PartKind.TOOL_RESULT}:
        return part
    name, call_id = change(part.name), change(part.call_id)
    try:
        value = json.loads(part.text)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict | list):
        return replace(part, name=name, call_id=call_id, text=change(part.text))
    return replace(part, name=name, call_id=call_id, text=as_json(_values(value, change, 0)))


def _values(value: Any, change: Callable[[str], str], depth: int, label: str = "") -> Any:
    """``label`` is the name of the field. "4917012345678" says nothing, and "phone:
    4917012345678" does, so both go to the clean-up together."""
    if depth > MOST_DEPTH:
        raise NotReadableError("Its data are nested too deeply.")
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, str | int | float):
        # A number can be a phone number or a card, so it is looked at as well.
        text = str(value)
        changed = change(f"{label}{text}").removeprefix(label)
        return value if changed == text else changed
    if isinstance(value, Mapping):
        return {
            change(str(name)): _values(item, change, depth + 1, f"{name}: ")
            for name, item in value.items()
        }
    return [_values(item, change, depth + 1, label) for item in value]


# --- To the database and back ---------------------------------------------------


def to_row(message: TraceMessage) -> dict[str, Any]:
    parts = []
    for part in message.parts:
        values = {"text": part.text, "name": part.name, "call_id": part.call_id}
        parts.append({"kind": part.kind.value} | {k: v for k, v in values.items() if v})
    return {"role": message.role, "parts": parts}


def from_row(row: Mapping[str, Any]) -> TraceMessage:
    return TraceMessage(
        role=row["role"],
        parts=tuple(Part(**{**part, "kind": PartKind(part["kind"])}) for part in row["parts"]),
    )

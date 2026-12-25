"""The signs that a request is too hard for the model that has it (RTR-17).

Three signs, from the cheapest to the most expensive one: the question is unlike the training
data, the answer fails a check that needs no right answer, or the model was unsure of its own
words. What an answer says is only looked at here, while the request is open.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from nx_gateway.familiar import LEAST_WORDS, MOST_WORDS_READ, hashes_of, unknown_share, words_of
from nx_gateway.settings import Check, Familiar, HardCase


class SignalKind(StrEnum):
    LOW_CONFIDENCE = "low_confidence"
    FAILED_CHECK = "failed_check"
    UNFAMILIAR = "unfamiliar"


@dataclass(frozen=True, slots=True, kw_only=True)
class Signal:
    kind: SignalKind
    what: str
    """What exactly was seen, from a short list of words. Never a text of the request."""
    value: float | None = None
    limit: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {name: value for name, value in asdict(self).items() if value is not None}

    @classmethod
    def read(cls, values: Mapping[str, Any]) -> Signal:
        return cls(**{**values, "kind": SignalKind(values["kind"])})


def is_new_question(messages: object) -> bool:
    """False while the agent only hands in the result of a tool."""
    last = messages[-1] if isinstance(messages, list) and messages else None
    return not (isinstance(last, dict) and last.get("role") in ("tool", "function"))


def unlike_training(profile: Familiar, question: str) -> Signal | None:
    words = words_of(question)
    return unlike_known(profile, words, hashes_of(words))


def unlike_known(
    profile: Familiar, words: Sequence[str], hashes: Mapping[str, int]
) -> Signal | None:
    """The same for a question whose words were read already."""
    if len(words) < LEAST_WORDS:
        return None
    if len(words) > profile.most_words and profile.most_words < MOST_WORDS_READ:
        return Signal(
            kind=SignalKind.UNFAMILIAR,
            what="longer_than_training",
            value=len(words),
            limit=profile.most_words,
        )
    share = unknown_share(profile, words, hashes)
    if share <= profile.most_unknown:
        return None
    return Signal(
        kind=SignalKind.UNFAMILIAR,
        what="unknown_words",
        value=round(share, 3),
        limit=profile.most_unknown,
    )


@dataclass(slots=True)
class _Call:
    id: str = ""
    name: str = ""
    arguments: str = ""
    is_function: bool = True


@dataclass(slots=True)
class Answer:
    """The first choice of an answer, whole or in pieces. It is gone when the request ends."""

    finish_reason: str | None = None
    refused: bool = False
    _texts: list[str] = field(default_factory=list)
    _calls: dict[int, _Call] = field(default_factory=dict)
    _logprobs: float = 0
    _tokens: int = 0

    def listen(self, choice: Mapping[str, Any]) -> None:
        """``choice`` has a ``message``, or in a stream a ``delta``."""
        if choice.get("index", 0) != 0:
            return
        if isinstance(reason := choice.get("finish_reason"), str):
            self.finish_reason = reason
        part = choice.get("message", choice.get("delta"))
        if isinstance(part, dict):
            if isinstance(text := part.get("content"), str):
                self._texts.append(text)
            self.refused |= bool(part.get("refusal"))
            calls = part.get("tool_calls")
            for number, call in enumerate(calls if isinstance(calls, list) else ()):
                if isinstance(call, dict):
                    self._call(call.get("index", number), call)
        logprobs = choice.get("logprobs")
        tokens = logprobs.get("content") if isinstance(logprobs, dict) else None
        for token in tokens if isinstance(tokens, list) else ():
            value = token.get("logprob") if isinstance(token, dict) else None
            if isinstance(value, int | float) and not math.isnan(value):
                self._logprobs += min(0.0, value)
                self._tokens += 1

    def _call(self, index: object, call: Mapping[str, Any]) -> None:
        known = self._calls.setdefault(index if isinstance(index, int) else 0, _Call())
        known.is_function &= call.get("type") in (None, "function")
        function = call.get("function")
        if isinstance(function, dict):
            known.name += str(function.get("name") or "")
            known.arguments += str(function.get("arguments") or "")
        known.id = known.id or str(call.get("id") or "")

    @property
    def text(self) -> str:
        return "".join(self._texts)

    @property
    def calls(self) -> Sequence[_Call]:
        return tuple(self._calls.values())

    def message(self) -> dict[str, Any] | None:
        """The answer as one message in the format of OpenAI. None when nothing came."""
        text, calls = self.text, self.calls
        if not text and not calls:
            return None
        message: dict[str, Any] = {"role": "assistant", "content": text or None}
        if calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in calls
            ]
        return message

    @property
    def confidence(self) -> float | None:
        """The mean probability that the model gave to its own tokens (the geometric mean).
        None: the model does not say it."""
        return math.exp(self._logprobs / self._tokens) if self._tokens else None


def look_at(rule: HardCase, payload: Mapping[str, Any], answer: Answer) -> Signal | None:
    """The sign that this answer is not good enough. A failed check comes first, because it is
    the surer one."""
    if (failed := _failed_check(rule.checks, payload, answer)) is not None:
        return Signal(kind=SignalKind.FAILED_CHECK, what=failed)
    least, confidence = rule.least_confidence, answer.confidence
    if least is None or confidence is None or confidence >= least:
        return None
    return Signal(
        kind=SignalKind.LOW_CONFIDENCE, what="unsure", value=round(confidence, 3), limit=least
    )


# Checks that need no right answer


def _failed_check(
    checks: Sequence[Check], payload: Mapping[str, Any], answer: Answer
) -> str | None:
    if answer.refused:
        return None
    if Check.EMPTY in checks and not answer.calls and not answer.text.strip():
        return "empty"
    if Check.CUT_OFF in checks and answer.finish_reason == "length":
        return "cut_off"
    if Check.TOOL_CALL in checks and (failed := _wrong_call(payload, answer)) is not None:
        return failed
    if Check.NOT_JSON in checks and not answer.calls:
        return _wrong_format(payload.get("response_format"), answer.text)
    return None


def _wrong_call(payload: Mapping[str, Any], answer: Answer) -> str | None:
    if payload.get("tool_choice") == "required" and not answer.calls:
        return "no_tool_call"
    tools = payload.get("tools")
    known: dict[str, Any] = {}
    for tool in tools if isinstance(tools, list) else ():
        function = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(function, dict) and isinstance(name := function.get("name"), str):
            known[name] = function.get("parameters")
    for call in answer.calls:
        if not call.is_function:
            continue
        if call.name not in known:
            return "unknown_tool"
        try:
            arguments = json.loads(call.arguments or "{}")
        except (ValueError, RecursionError):
            return "arguments_not_json"
        if not isinstance(arguments, dict) or not fits(arguments, known[call.name]):
            return "wrong_arguments"
    return None


def _wrong_format(wanted: object, text: str) -> str | None:
    kind = wanted.get("type") if isinstance(wanted, dict) else None
    if kind not in ("json_object", "json_schema"):
        return None
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return "not_json"
    assert isinstance(wanted, dict)
    if kind == "json_object":
        return None if isinstance(value, dict) else "wrong_fields"
    schema = wanted.get("json_schema")
    schema = schema.get("schema") if isinstance(schema, dict) else None
    return None if fits(value, schema) else "wrong_fields"


_TYPES: Mapping[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "null": (type(None),),
}
_MOST_LEVELS = 40


def fits(value: object, schema: object, whole: object = None, levels: int = _MOST_LEVELS) -> bool:
    """The parts of JSON Schema that say which fields and types there are. A word of a schema
    that is not here says nothing, so it is never the reason to pass a request up."""
    whole = schema if whole is None else whole
    if not isinstance(schema, dict) or levels == 0:
        return True

    def also(value: object, schema: object) -> bool:
        return fits(value, schema, whole, levels - 1)

    if isinstance(name := schema.get("$ref"), str) and not also(value, _part_of(whole, name)):
        return False
    if not _is_of_type(value, schema.get("type")):
        return False
    if isinstance(allowed := schema.get("enum"), list) and value not in allowed:
        return False
    if "const" in schema and value != schema["const"]:
        return False
    for word, enough in (("anyOf", any), ("oneOf", any), ("allOf", all)):
        options = schema.get(word)
        if isinstance(options, list) and options and not enough(also(value, o) for o in options):
            return False
    if isinstance(value, dict):
        fields = schema.get("properties")
        fields = fields if isinstance(fields, dict) else {}
        required = schema.get("required")
        more = schema.get("additionalProperties") is not False or "patternProperties" in schema
        return (
            all(name in value for name in (required if isinstance(required, list) else ()))
            and (more or set(value) <= set(fields))
            and all(also(value[name], fields[name]) for name in value if name in fields)
        )
    if isinstance(value, list) and "items" in schema:
        return all(also(item, schema["items"]) for item in value)
    return True


def _is_of_type(value: object, wanted: object) -> bool:
    names = wanted if isinstance(wanted, list) else [wanted]
    kinds = [_TYPES[name] for name in names if isinstance(name, str) and name in _TYPES]
    if not kinds:
        return True
    if isinstance(value, bool):  # In Python, True is a number.
        return (bool,) in kinds
    if isinstance(value, float) and value.is_integer() and (int,) in kinds:
        return True
    return any(isinstance(value, kind) for kind in kinds)


def _part_of(whole: object, name: str) -> object:
    """Only places in the same schema, such as "#/$defs/Claim"."""
    if not name.startswith("#"):
        return None
    part = whole
    for step in name[1:].split("/")[1:]:
        step = step.replace("~1", "/").replace("~0", "~")
        part = part.get(step) if isinstance(part, dict) else None
    return part

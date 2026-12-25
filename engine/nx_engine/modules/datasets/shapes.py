"""Turn a record of a file into a row, whichever of the usual formats it has (DAT-13).

The format is recognised for each record by its fields, so one file can mix several.

| Fields | Format |
| --- | --- |
| `kind`, `messages`, `origin` | the app's own rows |
| `messages`, also below `input` | OpenAI chat, TRL |
| `preferred_output`, `non_preferred_output` | OpenAI preference |
| `chosen`, `rejected` | TRL, Alpaca and ShareGPT preference |
| `conversations` | ShareGPT |
| `instruction`, `output` | Alpaca |
| `prompt`, `completion` | TRL, and OpenAI before chat |
| `question`, `answer` | a table, such as the app's own CSV |
| only `text` | plain text, from which the model learns to write on |
| anything else | the columns that the user names |

Links to the descriptions of these formats: docs/decisions/E11.9.md
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from pydantic import Field

from nx_engine.contracts.datasets import (
    Citation,
    Message,
    Mistake,
    NewRow,
    Preference,
    RowKind,
    RowOrigin,
    RowPurpose,
    Split,
    TeacherRecord,
    ToolCall,
)
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets.codec import mended
from nx_engine.modules.datasets.validate import ROLES, problem


class Shape(StrEnum):
    ROWS = "rows"
    CHAT = "chat"
    PREFERENCE = "preference"
    SHAREGPT = "sharegpt"
    ALPACA = "alpaca"
    PROMPT = "prompt"
    TABLE = "table"
    TEXT = "text"
    COLUMNS = "columns"


class ColumnMap(ContractModel):
    """Which column of an unknown table holds what. Only the first two are needed."""

    question: str | None = None
    answer: str | None = None
    worse_answer: str | None = None
    system: str | None = None
    category: str | None = None


class RoleName(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class ShapeSettings(ContractModel):
    columns: ColumnMap | None = Field(
        default=None, description="For a table whose columns have other names"
    )
    roles: dict[str, RoleName] = Field(
        default_factory=dict, description="What a role is that the app does not know"
    )
    split: Split = Field(
        default=Split.TRAIN, description="The side of rows for which the file names none"
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Reading:
    """What came out of one record."""

    shape: Shape | None
    row: NewRow | None = None
    # Why there is no row.
    problem: str | None = None
    # What the row does not keep, or how it was understood.
    notes: tuple[str, ...] = ()
    # Fields that no row keeps.
    ignored: tuple[str, ...] = ()
    unknown_role: str | None = None


class _Bad(Exception):
    def __init__(self, problem: str, *, role: str | None = None) -> None:
        super().__init__(problem)
        self.problem = problem
        self.role = role


# Other names that the usual formats have for the same roles.
_ROLES = {
    "human": "user",
    "gpt": "assistant",
    "chatgpt": "assistant",
    "model": "assistant",
    "bot": "assistant",
    "function": "tool",
    "observation": "tool",
}
_CALL = "function_call"
_MESSAGE_FIELDS = {
    "role",
    "from",
    "content",
    "value",
    "name",
    "weight",
    "tool_calls",
    "tool_call_id",
    "function_call",
    "refusal",
}
_USED = {
    Shape.CHAT: {"messages", "input", "tools", "functions"},
    Shape.PREFERENCE: {
        "messages", "input", "preferred_output", "non_preferred_output", "prompt", "question",
        "instruction", "conversations", "system", "chosen", "rejected", "tools", "functions",
        "why_better",
    },
    Shape.SHAREGPT: {"conversations", "system", "tools"},
    Shape.ALPACA: {"instruction", "input", "output", "system", "history"},
    Shape.PROMPT: {"prompt", "completion", "label", "tools"},
    Shape.TABLE: {"question", "answer", "worse_answer", "system", "side", "made_up", "why_better"},
    Shape.TEXT: {"text"},
    Shape.COLUMNS: set(),
}  # fmt: skip
# What files with plain text say about each text. Any other field, such as a label, means that the
# text is something else, and then the user names the columns.
_ABOUT_TEXT = {"category", "id", "meta", "metadata", "source", "title", "url"}


def shape_of(value: Mapping[str, Any]) -> Shape | None:
    """The format of a record, from the fields that are not empty."""
    has = {name for name, item in value.items() if item is not None}
    if {"kind", "messages", "origin"} <= has:
        return Shape.ROWS
    if "preferred_output" in has or {"chosen", "rejected"} <= has:
        return Shape.PREFERENCE
    if "messages" in has or ("input" in has and "messages" in _object(value["input"])):
        return Shape.CHAT
    for shape, needed in (
        (Shape.SHAREGPT, {"conversations"}),
        (Shape.ALPACA, {"instruction", "output"}),
        (Shape.PROMPT, {"prompt", "completion"}),
        (Shape.TABLE, {"question", "answer"}),
    ):
        if needed <= has:
            return shape
    # An empty answer is a row with a problem, and not an unknown format.
    if {"question", "answer"} <= set(value):
        return Shape.TABLE
    if {"instruction", "output"} <= set(value):
        return Shape.ALPACA
    if "text" in has and has <= {"text", *_ABOUT_TEXT}:
        return Shape.TEXT
    return None


def read(value: Mapping[str, Any], settings: ShapeSettings) -> Reading:
    """Turn one record into a row. A record that cannot be used says why."""
    mapped = settings.columns
    shape = shape_of(value)
    if mapped and mapped.question and mapped.question in value:
        shape = Shape.COLUMNS
    if shape is None:
        names = ", ".join(f"“{name}”" for name in list(value)[:8]) or "none"
        return Reading(
            shape=None,
            problem=f"Its fields say nothing to the app: {names}. Name the columns that hold "
            "the question and the answer.",
        )
    reader = _Reader(settings)
    try:
        row = reader.row(shape, value)
    except _Bad as bad:
        return Reading(shape=shape, problem=bad.problem, unknown_role=bad.role)
    if (found := problem(row)) is not None:
        return Reading(shape=shape, problem=found[0])
    return Reading(
        shape=shape, row=row, notes=tuple(dict.fromkeys(reader.notes)), ignored=reader.ignored()
    )


def _object(value: object) -> Mapping[str, Any]:
    """An object, also when a table holds it as JSON text."""
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, Mapping) else {}


def _list(value: object, name: str) -> Sequence[Any]:
    """A list, also when a table holds it as JSON text."""
    if isinstance(value, str) and value.lstrip().startswith("["):
        try:
            value = json.loads(value)
        except ValueError as error:
            raise _Bad(f"The field “{name}” is no valid JSON.") from error
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise _Bad(f"The field “{name}” is no list.")
    return value


def _holds_messages(text: str) -> bool:
    """Whether a cell of a table is a list of messages, written as JSON."""
    if not text.lstrip().startswith("["):
        return False
    try:
        found = json.loads(text)
    except ValueError:
        return False
    return (
        isinstance(found, list)
        and bool(found)
        and all(isinstance(m, dict) and ("role" in m or "from" in m) for m in found)
    )


def _text(value: object, name: str) -> str | None:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool | int | float):
        return str(value)
    raise _Bad(f"The field “{name}” is no text.")


def canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


class _Reader:
    def __init__(self, settings: ShapeSettings) -> None:
        self._settings = settings
        self.notes: list[str] = []
        self._ignored: dict[str, None] = {}

    def ignored(self) -> tuple[str, ...]:
        return tuple(self._ignored)

    def row(self, shape: Shape, value: Mapping[str, Any]) -> NewRow:
        if shape is Shape.ROWS:
            return self._own(value)
        inner = _object(value.get("input")) if shape in (Shape.CHAT, Shape.PREFERENCE) else {}
        fields = {**value, **inner} if "messages" in inner else dict(value)
        if "messages" in inner:
            fields.pop("input", None)
        category = fields.get("category")
        columns = self._settings.columns
        if shape is Shape.COLUMNS and columns is not None:
            used = {v for v in columns.model_dump().values() if v}
            category = fields.get(columns.category) if columns.category else category
        else:
            used = _USED[shape]
        for name, item in fields.items():
            if name not in used and name != "category" and item is not None:
                self._ignored[name] = None
        chosen: tuple[Message, ...] = ()
        rejected: tuple[Message, ...] = ()
        match shape:
            case Shape.CHAT:
                messages = self.messages(fields["messages"], "messages")
            case Shape.PREFERENCE:
                messages, chosen, rejected = self._preference(fields)
            case Shape.SHAREGPT:
                messages = self._sharegpt(fields)
            case Shape.ALPACA:
                messages = (*self._alpaca(fields), _answer(_text(fields["output"], "output")))
            case Shape.PROMPT:
                if _is_bad(fields.get("label")):
                    raise _Bad(
                        "It is marked as a bad answer, and the model would learn from it. A bad "
                        "answer is only of use next to a better one."
                    )
                messages = (
                    # Files for completion models put a space in front of each answer.
                    *self._turns(fields["prompt"], "prompt", "user", strip=True),
                    *self._turns(fields["completion"], "completion", "assistant", strip=True),
                )
            case Shape.TEXT:
                messages = (_answer(_text(fields["text"], "text")),)
            case _:
                messages, rejected = self._table(shape, fields)
                if rejected:
                    messages, chosen = messages[:-1], messages[-1:]
        side = self._settings.split
        if shape is Shape.TABLE and fields.get("side") in set(Split):
            side = Split(fields["side"])
        reason = _text(fields.get("why_better"), "why_better") if chosen or rejected else None
        reason, category = mended(reason), mended(category)
        return NewRow(
            kind=RowKind.PREFERENCE if chosen or rejected else RowKind.CHAT,
            messages=messages,
            chosen=chosen,
            rejected=rejected,
            tools=self._tools(fields),
            category=(_text(category, "category") or "").strip()[:200] or None,
            split=side,
            origin=RowOrigin.IMPORT,
            synthetic=shape is Shape.TABLE and fields.get("made_up") == "yes",
            preference=Preference(reason=reason) if reason else None,
        )

    # The formats

    def _preference(
        self, fields: Mapping[str, Any]
    ) -> tuple[tuple[Message, ...], tuple[Message, ...], tuple[Message, ...]]:
        openai = fields.get("preferred_output") is not None
        better, worse = (
            ("preferred_output", "non_preferred_output") if openai else ("chosen", "rejected")
        )
        strip = fields.get("prompt") is not None
        chosen = self._turns(fields[better], better, "assistant", strip=strip)
        rejected = self._turns(fields.get(worse), worse, "assistant", strip=strip)
        # Some files put the whole conversation into both answers.
        shared = 0
        while shared < min(len(chosen), len(rejected)) - 1 and chosen[shared] == rejected[shared]:
            shared += 1
        if shared and chosen[0].role != "assistant":
            return chosen[:shared], chosen[shared:], rejected[shared:]
        if fields.get("messages") is not None:
            prompt = self.messages(fields["messages"], "messages")
        elif fields.get("conversations") is not None:
            prompt = self._sharegpt(fields)
        elif fields.get("instruction") is not None:
            prompt = self._alpaca(fields)
        else:
            name = "prompt" if fields.get("prompt") is not None else "question"
            if fields.get(name) is None:
                raise _Bad("It has two answers, and no question that they belong to.")
            prompt = (
                *_system(_text(fields.get("system"), "system")),
                *self._turns(fields[name], name, "user", strip=strip),
            )
        return prompt, chosen, rejected

    def _sharegpt(self, fields: Mapping[str, Any]) -> tuple[Message, ...]:
        return (
            *_system(_text(fields.get("system"), "system")),
            *self.messages(fields["conversations"], "conversations"),
        )

    def _alpaca(self, fields: Mapping[str, Any]) -> tuple[Message, ...]:
        """Everything before the answer."""
        out = list(_system(_text(fields.get("system"), "system")))
        history = fields.get("history")
        for turn in () if history is None else _list(history, "history"):
            if not isinstance(turn, Sequence) or isinstance(turn, str) or len(turn) != 2:
                raise _Bad("The field “history” does not hold pairs of a question and an answer.")
            out += [
                Message(role="user", content=_text(turn[0], "history")),
                _answer(_text(turn[1], "history")),
            ]
        parts = (_text(fields.get(name), name) for name in ("instruction", "input"))
        out.append(Message(role="user", content="\n".join(p for p in parts if p)))
        return tuple(out)

    def _table(
        self, shape: Shape, fields: Mapping[str, Any]
    ) -> tuple[tuple[Message, ...], tuple[Message, ...]]:
        """The conversation with its answer, and the worse answer if there is one."""
        columns = self._settings.columns
        if shape is Shape.TABLE or columns is None:
            columns = ColumnMap(
                question="question", answer="answer", worse_answer="worse_answer", system="system"
            )

        def cell(name: str | None) -> str | None:
            return None if name is None else _text(fields.get(name), name)

        messages = (
            *_system(cell(columns.system)),
            Message(role="user", content=cell(columns.question)),
            _answer(cell(columns.answer)),
        )
        worse = cell(columns.worse_answer)
        return messages, (_answer(worse),) if worse else ()

    def _own(self, value: Mapping[str, Any]) -> NewRow:
        """The app's own format, which keeps every field."""
        talk = ("messages", "chosen", "rejected")
        value = {name: v if name in talk else mended(v) for name, v in value.items()}
        try:
            return NewRow(
                kind=RowKind(value["kind"]),
                messages=tuple(self._as_written(value["messages"], "messages")),
                chosen=tuple(self._as_written(value.get("chosen") or (), "chosen")),
                rejected=tuple(self._as_written(value.get("rejected") or (), "rejected")),
                tools=self._tools(value),
                category=_text(value.get("category"), "category"),
                split=Split(value.get("split") or self._settings.split),
                origin=RowOrigin(value["origin"]),
                purpose=RowPurpose(value.get("purpose") or RowPurpose.ANSWER),
                synthetic=bool(value.get("synthetic")),
                citations=tuple(
                    # A file from before a field was there does not have it.
                    Citation(**{k: c[k] for k in Citation.__slots__ if k in c})
                    for c in value.get("citations") or ()
                ),
                teacher=_model(value.get("teacher")),
                written_by=_text(value.get("written_by"), "written_by"),
                preference=_why(value.get("preference")),
            )
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise _Bad(
                f"It looks like a row of this app, and one of its fields is wrong: {error}."
            ) from error

    def _tools(self, fields: Mapping[str, Any]) -> str | None:
        tools = fields.get("tools")
        if tools is None and fields.get("functions") is not None:
            # The older name, from before "tools".
            tools = [
                {"type": "function", "function": f} for f in _list(fields["functions"], "functions")
            ]
        if tools is None or tools == "" or tools == []:
            return None
        return canonical(mended(_list(tools, "tools")))

    # Messages

    def _turns(
        self, value: object, name: str, role: str, *, strip: bool = False
    ) -> tuple[Message, ...]:
        """One text, one message or a list of messages."""
        if value is None:
            raise _Bad(f"The field “{name}” is empty.")
        if isinstance(value, Mapping):
            return self.messages([value], name)
        if isinstance(value, str) and not _holds_messages(value):
            return (Message(role=role, content=value.strip() if strip else value),)
        return self.messages(value, name)

    def messages(self, value: object, name: str) -> tuple[Message, ...]:
        out = self._as_written(value, name)
        _link(out)
        return tuple(out)

    def _as_written(self, value: object, name: str) -> list[Message]:
        return [self._message(item) for item in _list(value, name)]

    def _message(self, item: object) -> Message:
        if not isinstance(item, Mapping):
            raise _Bad("One of its messages is no object with a role and a content.")
        said = item.get("role") if item.get("role") is not None else item.get("from")
        given = str(said or "").strip()
        role = self._settings.roles.get(given, given.lower())
        role = _ROLES.get(role, role)
        content = item.get("content") if item.get("content") is not None else item.get("value")
        for name, field in item.items():
            if name not in _MESSAGE_FIELDS and field is not None:
                self._ignored[f"messages.{name}"] = None
        if role == _CALL:
            return Message(role="assistant", content=None, tool_calls=_written_calls(content))
        if role not in ROLES:
            raise _Bad(
                f"The role “{given}” is not known." if given else "A message has no role.",
                role=given or None,
            )
        calls = tuple(_call(call) for call in item.get("tool_calls") or () if call is not None)
        if item.get(_CALL) is not None:
            calls += (_call(item[_CALL]),)
        text = self._content(content)
        if not text and isinstance(item.get("refusal"), str):
            text = item["refusal"]
        return Message(
            role=role,
            content=text,
            name=_text(item.get("name"), "name"),
            tool_calls=calls,
            tool_call_id=_text(item.get("tool_call_id"), "tool_call_id"),
            learn=not (role == "assistant" and item.get("weight") == 0),
        )

    def _content(self, content: object) -> str | None:
        """The text of a message, which can also be a list of parts."""
        if content is None or isinstance(content, str):
            return content
        if not isinstance(content, Sequence):
            raise _Bad("The content of a message is no text.")
        texts = []
        for part in content:
            if isinstance(part, str):
                texts.append(part)
                continue
            kind = part.get("type") if isinstance(part, Mapping) else None
            text = part.get("text", part.get("refusal")) if isinstance(part, Mapping) else None
            if not isinstance(text, str):
                raise _Bad(
                    f"A message holds something that is no text ({kind or 'unknown'}). The app "
                    "trains on text only."
                )
            texts.append(text)
        return "\n".join(texts)


def _model(value: Any) -> TeacherRecord | None:
    """A model of the app's own format."""
    if value is None:
        return None
    return TeacherRecord(**{k: value.get(k) for k in TeacherRecord.__slots__})


def _why(value: Any) -> Preference | None:
    if value is None:
        return None
    mistake = value.get("mistake")
    return Preference(
        reason=_text(value.get("reason"), "reason"),
        mistake=None if mistake is None else Mistake(mistake),
        harmful=bool(value.get("harmful")),
        rejected_teacher=_model(value.get("rejected_teacher")),
    )


def _system(text: str | None) -> tuple[Message, ...]:
    return (Message(role="system", content=text),) if text and text.strip() else ()


def _is_bad(label: object) -> bool:
    """Whether a file with ratings of single answers calls this one bad. In a table it is text."""
    return str(label).strip().casefold() in ("false", "0")


def _answer(text: str | None) -> Message:
    return Message(role="assistant", content=text)


def _call(value: object) -> ToolCall:
    """The ID stays empty when the file has none. `_link` then gives one."""
    call = _object(value)
    function = _object(call.get("function")) or call
    name, arguments = function.get("name"), function.get("arguments")
    if not isinstance(name, str) or not name:
        raise _Bad("A call of a tool has no name.")
    if not isinstance(arguments, str):
        arguments = canonical({} if arguments is None else arguments)
    return ToolCall(id=str(call.get("id") or ""), name=name, arguments=arguments)


def _written_calls(content: object) -> tuple[ToolCall, ...]:
    """ShareGPT writes a call as JSON text: one object, or a list of them."""
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError as error:
            raise _Bad("A call of a tool is no valid JSON.") from error
    items: Iterable[object] = content if isinstance(content, list) else [content]
    return tuple(_call(item) for item in items)


def _link(messages: list[Message]) -> None:
    """Give each result of a tool the call that it answers, where the file does not say it."""
    waiting: list[str] = []
    made = 0
    for index, message in enumerate(messages):
        if message.tool_calls:
            calls = []
            for call in message.tool_calls:
                made += 1
                calls.append(call if call.id else replace(call, id=f"call_{made}"))
            messages[index] = replace(message, tool_calls=tuple(calls))
            waiting += [call.id for call in calls]
        elif message.role == "tool":
            if message.tool_call_id is None and waiting:
                messages[index] = replace(message, tool_call_id=waiting[0])
            answered = messages[index].tool_call_id
            if answered in waiting:
                waiting.remove(answered)

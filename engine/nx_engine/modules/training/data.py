"""Which rows of a dataset version each method learns from, and in which form the worker gets them.

A dataset has two kinds of rows, conversations and pairs of answers. A conversation that is one
text of the assistant, without any question, is plain text. One that only asks is for on-policy
distillation. docs/decisions/E14.9.md says why.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import islice
from typing import Any

from nx_engine.contracts.datasets import (
    DatasetRow,
    Datasets,
    DatasetVersion,
    Message,
    RowKind,
    RowPurpose,
    Split,
)
from nx_engine.contracts.training import Method

ROWS_READ = 2_000
"""Rows to look at for the longest one."""


class Form(StrEnum):
    """What a row can teach."""

    CONVERSATION = "conversation"
    TEXT = "text"
    PAIR = "pair"
    QUESTION = "question"


def form_of(row: DatasetRow) -> Form:
    if row.kind is RowKind.PREFERENCE:
        return Form.PAIR
    if row.purpose is RowPurpose.QUESTION:
        return Form.QUESTION
    if len(row.messages) == 1 and row.messages[0].role == "assistant":
        message = row.messages[0]
        if (message.content or "").strip() and not message.tool_calls:
            return Form.TEXT
    return Form.CONVERSATION


def name_of(version: DatasetVersion) -> str:
    return f"{version.dataset_name}, version {version.number}"


# --- The lines of a file for the worker ------------------------------------------------


def message_json(message: Message) -> dict[str, Any]:
    """The shape that chat templates read."""
    out: dict[str, Any] = {"role": message.role, "content": message.content or ""}
    if message.name is not None:
        out["name"] = message.name
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    if message.role == "assistant" and not message.learn:
        out["learn"] = False
    return out


def lines_of(method: Method, row: DatasetRow) -> Iterator[dict[str, Any]]:
    """Only what a model learns from. The trail and the names of people stay here. Nothing for a
    row that this method cannot use."""
    form = form_of(row)
    tools = {} if row.tools is None else {"tools": json.loads(row.tools)}
    messages = [message_json(message) for message in row.messages]
    chosen, rejected = (
        [message_json(message) for message in answer] for answer in (row.chosen, row.rejected)
    )
    head = {"row_id": row.row_id}
    match method:
        case Method.SFT if form is Form.CONVERSATION:
            yield head | {"messages": messages} | tools
        case Method.CONTINUED_PRETRAINING if form is Form.TEXT:
            yield head | {"text": row.messages[0].content}
        case Method.DPO | Method.ORPO if form is Form.PAIR:
            yield head | {"prompt": messages, "chosen": chosen, "rejected": rejected} | tools
        case Method.KTO if form is Form.PAIR:
            yield head | {"prompt": messages, "answer": chosen, "good": True} | tools
            yield head | {"prompt": messages, "answer": rejected, "good": False} | tools
        case Method.DISTIL_ON_POLICY if question := _question_of(row):
            yield head | {"prompt": [message_json(message) for message in question]} | tools
        case Method.KTO if _ends_with_an_answer(row):
            yield head | {"prompt": messages[:-1], "answer": messages[-1:], "good": True} | tools
        case Method.GRPO if _ends_with_an_answer(row):
            # The model writes its own answers. The one of the row is what the graders compare.
            yield head | {"prompt": messages[:-1], "reference": messages[-1]["content"]} | tools
        case _:
            return


def _question_of(row: DatasetRow) -> list[Message]:
    """What the model answers itself in on-policy distillation. An answer that the row has at its
    end is left out. Empty when nobody asks anything."""
    if form_of(row) not in (Form.CONVERSATION, Form.QUESTION):
        return []
    messages = list(row.messages)
    if messages[-1].role == "assistant":
        messages.pop()
    return messages if messages and messages[-1].role in ("user", "tool") else []


def _ends_with_an_answer(row: DatasetRow) -> bool:
    """A conversation that somebody put into a dataset to learn from has a good answer."""
    last = row.messages[-1]
    return form_of(row) is Form.CONVERSATION and last.role == "assistant" and last.learn


# --- What a version has for each method ------------------------------------------------


def tokens_of(row: DatasetRow) -> int:
    """A careful guess, because each model cuts text in its own way: 3 plain characters or 1
    other character for a token, and 8 tokens around each message (proposed)."""
    sides = [[*row.messages, *side] for side in (row.chosen, row.rejected) if side]
    most = 0
    for messages in sides or [list(row.messages)]:
        text = "".join(
            (message.content or "") + "".join(call.arguments for call in message.tool_calls)
            for message in messages
        )
        plain = sum(character < "\x80" for character in text)
        most = max(most, math.ceil(plain / 3) + len(text) - plain + 8 * len(messages))
    return most + math.ceil(len(row.tools or "") / 3)


@dataclass(frozen=True, slots=True)
class Contents:
    """The training part of a dataset version."""

    rows: dict[Form, int] = field(default_factory=dict)
    longest_tokens: dict[Form, int] = field(default_factory=dict)
    """An estimate from the characters."""
    text_tokens: tuple[int, ...] = ()
    """The same for each plain text that was read."""

    def of(self, form: Form) -> int:
        return self.rows.get(form, 0)

    def rows_for(self, method: Method) -> int:
        """Lines that the worker gets."""
        return sum(_LINES[method].get(form, 0) * count for form, count in self.rows.items())

    def longest_for(self, method: Method) -> int:
        return max((self.longest_tokens.get(form, 0) for form in _LINES[method]), default=0)

    def pieces(self, longest: int) -> int:
        """Rows that the plain texts make when a row holds at most `longest` tokens. A longer
        text becomes several rows."""
        count = self.of(Form.TEXT)
        if not count or not self.text_tokens:
            return count
        made = sum(math.ceil(tokens / longest) for tokens in self.text_tokens)
        return round(made * count / len(self.text_tokens))


_LINES: dict[Method, dict[Form, int]] = {
    Method.SFT: {Form.CONVERSATION: 1},
    Method.CONTINUED_PRETRAINING: {Form.TEXT: 1},
    Method.DPO: {Form.PAIR: 1},
    Method.ORPO: {Form.PAIR: 1},
    Method.KTO: {Form.CONVERSATION: 1, Form.PAIR: 2},
    Method.GRPO: {Form.CONVERSATION: 1},
    Method.DISTIL_ON_POLICY: {Form.CONVERSATION: 1, Form.QUESTION: 1},
}

_known: dict[str, Contents] = {}


def contents_of(version: DatasetVersion, datasets: Datasets) -> Contents:
    """A frozen version never changes, so it is looked at once."""
    key = f"{version.id} {version.digest}"
    if version.digest is None:
        return _look(version, datasets)
    if key not in _known:
        found = _look(version, datasets)
        while len(_known) >= 100:
            _known.pop(next(iter(_known)), None)
        _known[key] = found
    return _known[key]


def _look(version: DatasetVersion, datasets: Datasets) -> Contents:
    """Reads the first rows. The others are read only when the first ones are not all alike."""
    rows = iter(datasets.iter_rows(version.id, split=Split.TRAIN))
    counts: dict[Form, int] = {}
    longest: dict[Form, int] = {}
    texts: list[int] = []
    for row in islice(rows, ROWS_READ):
        form = form_of(row)
        counts[form] = counts.get(form, 0) + 1
        tokens = tokens_of(row)
        longest[form] = max(longest.get(form, 0), tokens)
        if form is Form.TEXT:
            texts.append(tokens)
    if len(counts) == 1 and len(version.kinds) == 1:
        every = version.rows_by_split.get(Split.TRAIN, 0)
        return Contents(dict.fromkeys(counts, every), longest, tuple(texts))
    for row in rows:
        form = form_of(row)
        counts[form] = counts.get(form, 0) + 1
        longest.setdefault(form, tokens_of(row))
    return Contents(counts, longest, tuple(texts))

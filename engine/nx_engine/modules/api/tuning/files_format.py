"""Reads a file for tuning as OpenAI describes it, and names the first line that is something else.

`datasets` can read more formats than these two, and it would skip a record that it does not understand. A script
that was written for OpenAI expects that every line counts. So a file that differs is refused here, when it
arrives.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

LONGEST_LINE: Final = 4 * 1024 * 1024
_ROLES: Final = ("system", "developer", "user", "assistant", "tool", "function")
_CHAT: Final = {"messages", "tools", "parallel_tool_calls", "functions"}
_PAIR: Final = {"input", "preferred_output", "non_preferred_output"}


class Content(StrEnum):
    CHAT = "chat"
    """`{"messages": [...]}`"""
    PAIRS = "pairs"
    """`{"input": {"messages": [...]}, "preferred_output": [...], "non_preferred_output": [...]}`"""


@dataclass(frozen=True, slots=True)
class Checked:
    content: Content
    rows: int


class LineError(Exception):
    """One line is not what a file for tuning has there."""

    def __init__(self, number: int, problem: str) -> None:
        super().__init__(f"Line {number:,}: {problem}")
        self.number = number


class _WrongError(Exception):
    pass


def check(lines: Iterable[bytes]) -> Checked:
    """Raises `LineError` for the first line that is wrong. An empty line is one, too."""
    content: Content | None = None
    number = 0
    for number, line in enumerate(lines, 1):
        try:
            found = _content_of(line, first=number == 1)
            if content not in (None, found):
                raise _WrongError(
                    f"it has {_NAMES[found]}, and the lines before have {_NAMES[content]}. Use one file for each."
                )
        except _WrongError as error:
            raise LineError(number, str(error)) from None
        content = found
    if content is None:
        raise LineError(1, "the file is empty.")
    return Checked(content, number)


_NAMES: Final[Mapping[Content | None, str]] = {
    Content.CHAT: "a conversation",
    Content.PAIRS: "a pair of a better and a worse answer",
}


def _content_of(line: bytes, *, first: bool) -> Content:
    if len(line) > LONGEST_LINE:
        raise _WrongError(f"it is longer than {LONGEST_LINE // 1024 // 1024} MB.")
    if first:
        line = line.removeprefix(b"\xef\xbb\xbf")
    if not line.strip():
        raise _WrongError("it is empty. Each line holds one example.")
    try:
        row = json.loads(line)
    except UnicodeDecodeError:
        raise _WrongError("it is not in UTF-8.") from None
    except (ValueError, RecursionError):
        raise _WrongError(
            "it is not JSON. A file for tuning is in the format JSONL, with one object in each line."
        ) from None
    if not isinstance(row, dict):
        raise _WrongError("it is JSON, but no object with fields.")
    if "messages" in row:
        _only(row, _CHAT, "a conversation")
        _conversation(row, "messages", ends_with_answer=True)
        return Content.CHAT
    if "preferred_output" in row or "non_preferred_output" in row:
        _only(row, _PAIR, "a pair")
        asked = row.get("input")
        if not isinstance(asked, dict):
            raise _WrongError("`input` is missing. It holds the `messages` before the two answers.")
        _only(asked, _CHAT, "`input`")
        _conversation(asked, "messages", ends_with_answer=False)
        for name in ("preferred_output", "non_preferred_output"):
            _conversation(row, name, ends_with_answer=True)
        return Content.PAIRS
    if "prompt" in row and "completion" in row:
        raise _WrongError(
            "it has `prompt` and `completion`, the format from before chat models. Write it as "
            '{"messages": [{"role": "user", "content": …}, {"role": "assistant", "content": …}]}.'
        )
    raise _WrongError(
        "it has no `messages`. The app can read other formats too, under “Datasets”, but not for a tuning job."
    )


def _only(row: Mapping[str, Any], known: set[str], what: str) -> None:
    if unknown := sorted(set(row) - known):
        raise _WrongError(f"the field `{unknown[0]}` does not belong to {what}.")


def _conversation(row: Mapping[str, Any], name: str, *, ends_with_answer: bool) -> None:
    messages = row.get(name)
    if not isinstance(messages, list) or not messages:
        raise _WrongError(f"`{name}` is not a list with at least one message.")
    for place, message in enumerate(messages, 1):
        _message(message, f"message {place} of `{name}`")
    if ends_with_answer and messages[-1]["role"] != "assistant":
        raise _WrongError(
            f"the last message of `{name}` is not from the role `assistant`, so there is no answer to learn."
        )
    tools = row.get("tools")
    if tools is not None and not isinstance(tools, list):
        raise _WrongError("`tools` is not a list.")


def _message(message: object, where: str) -> None:
    if not isinstance(message, dict):
        raise _WrongError(f"{where} is no object with fields.")
    role = message.get("role")
    if role not in _ROLES:
        raise _WrongError(f"{where} has the role {role!r}. The roles are {', '.join(_ROLES)}.")
    if message.get("weight") not in (None, 0, 1):
        raise _WrongError(f"{where} has a `weight` that is neither 0 nor 1.")
    content = message.get("content")
    if content is None:
        if role == "assistant" and (message.get("tool_calls") or message.get("function_call")):
            return
        raise _WrongError(f"{where} has no `content`.")
    if isinstance(content, str):
        return
    if not isinstance(content, Sequence) or not content:
        raise _WrongError(f"the `content` of {where} is neither a text nor a list of parts.")
    for part in content:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind != "text":
            raise _WrongError(
                f"{where} has a part of the type {kind!r}. The models here learn from text only."
            )

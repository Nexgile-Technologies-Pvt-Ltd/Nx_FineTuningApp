"""Guesses how many tokens a text needs, without the tokenizer of the model.

A guess decides only when it is far from the limit. Near the limit the service counts.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from nx_engine.contracts.llm import Message

BYTES_PER_TOKEN = 4
"""The usual size of a token in English text."""

_FEWEST_BYTES = 2.5
_MOST_BYTES = 8.0
_PER_MESSAGE = 8
"""What the template of a chat model adds around each message."""


def guess(texts: Iterable[str]) -> int:
    """A middle value, for records where the service did not say its own number."""
    return sum(math.ceil(_size(text) / BYTES_PER_TOKEN) for text in texts)


def at_most(messages: Iterable[Message]) -> int:
    """Hardly any text needs more than this. For money that is held before a call."""
    return sum(math.ceil(_size(m.content) / _FEWEST_BYTES) + _PER_MESSAGE for m in messages)


def at_least(messages: Iterable[Message]) -> int:
    """Hardly any text needs fewer than this."""
    return sum(math.floor(_size(m.content) / _MOST_BYTES) for m in messages)


def _size(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))

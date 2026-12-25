"""A small model that says how well each model of a task would answer a question (RTR-15).

The engine trains it with the customer's own test results. Here it only counts: each word of
the question adds or takes a little from the chance of each model. This is a logistic
regression, once for each model and vote. The votes were trained with other draws of the same
cases, so where they do not agree, the cases do not say enough.

No word is stored. A word becomes one of a few thousand numbers, and several words share one.
"""

from __future__ import annotations

import base64
import math
import sys
from array import array
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache

from nx_gateway.familiar import hashes_of, words_of
from nx_gateway.settings import WORD_NUMBERS, Learned
from nx_gateway.signals import unlike_known

FACTS = 3
"""What ``facts_of`` says about a question."""
_LONG = 2_000


@dataclass(frozen=True, slots=True)
class Chances:
    """How likely a good answer to one question is."""

    of: Mapping[str, tuple[float, ...]]
    """For each model that was trained, one chance for each vote."""
    is_familiar: bool
    """False: the question is unlike the cases of the tests."""


def numbers_of(hashes: Mapping[str, int]) -> list[int]:
    """Each different word as a number below ``WORD_NUMBERS``."""
    return sorted({value % WORD_NUMBERS for value in hashes.values()})


def facts_of(text: str, words: Sequence[str]) -> tuple[float, ...]:
    """The length, the share of numbers, and the lines, each from 0 to 1. ``words_of`` writes
    every number as 0."""
    count = max(1, len(words))
    lines = text.count("\n", 0, 100_000) + 1
    return (
        min(1.0, math.log1p(len(words)) / math.log1p(_LONG)),
        sum("0" in word for word in words) / count,
        min(1.0, math.log1p(lines) / math.log1p(_LONG)),
    )


def chances_for(learned: Learned, text: str) -> Chances:
    words = words_of(text)
    hashes = hashes_of(words)
    numbers, facts = numbers_of(hashes), facts_of(text, words)
    part = 1 / math.sqrt(len(numbers)) if numbers else 0.0
    sums = _sums(learned.words, len(learned.starts), numbers)
    each = [
        _chance(
            start
            + part * scale * total
            + sum(fact * weight for fact, weight in zip(facts, of_facts, strict=True))
        )
        for start, scale, total, of_facts in zip(
            learned.starts, learned.scales, sums, learned.facts, strict=True
        )
    ]
    votes = learned.votes
    return Chances(
        {
            model.target_id: tuple(each[at * votes : (at + 1) * votes])
            for at, model in enumerate(learned.models)
        },
        is_familiar=unlike_known(learned.familiar, words, hashes) is None,
    )


def _chance(value: float) -> float:
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, value))))


def _sums(words: str, columns: int, numbers: Sequence[int]) -> list[int]:
    """The sum of the weights in each column."""
    rows = _rows_of(words, columns)
    total = sum(rows[number] for number in numbers)
    found = array("I", total.to_bytes(columns * _LANE, sys.byteorder))
    return [value - 128 * len(numbers) for value in found]


_LANE = array("I").itemsize


@lru_cache(maxsize=16)
def _rows_of(words: str, columns: int) -> tuple[int, ...]:
    """The weights of each word as one large number, in which every column has a place of its
    own. One addition then adds all columns. That is about 40 times as fast as one by one.
    With 128 added, no weight is below zero, so no column can take from its neighbour."""
    weights = array("I", (value + 128 for value in memoryview(base64.b64decode(words)).cast("b")))
    size = columns * _LANE
    raw = weights.tobytes()
    return tuple(
        int.from_bytes(raw[at : at + size], sys.byteorder) for at in range(0, len(raw), size)
    )

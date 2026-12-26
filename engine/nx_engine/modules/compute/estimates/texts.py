"""How long the rows of a dataset are, without the tokenizer of the model.

The tokenizer is in the add-on pack and in the files of the model, and both may still be
missing when somebody asks. So this counts letters, and answers with a low and a high number
of tokens. The worker counts exactly before the first step.
"""

from __future__ import annotations

import math
import threading
from array import array
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from nx_engine.contracts.datasets import (
    DatasetRow,
    Datasets,
    DatasetVersion,
    Message,
    RowKind,
    RowPurpose,
    Split,
    VersionState,
)
from nx_engine.contracts.training import Method

ROWS_READ = 20_000
"""More rows are not read, because an estimate has to appear at once."""
KEPT = 8

LOW_LETTERS, HIGH_LETTERS = 5.0, 2.5
"""Letters for one token, from plain English to a language that the tokenizer knows less well."""
LOW_SIGN, HIGH_SIGN = 0.6, 2.0
"""Tokens for one sign of Chinese, Japanese or Korean, and for other signs from there on."""
FIRST_SIGN = "\u2e80"
LOW_TURN, HIGH_TURN = 4, 12
"""Tokens that the chat format adds to each message."""


@dataclass(frozen=True, slots=True)
class Lengths:
    """The low and the high number of tokens for each text that the model gets."""

    rows: int
    """Rows that the worker gets from the training split, also from those that were not read."""
    read: int
    """How many of them were read."""
    low: array[int]
    high: array[int]
    """One for each row, and two for a pair of answers."""
    in_dataset: int
    """All rows of the training split, for every method."""
    is_split: bool = False
    """Plain text: one that is too long becomes several rows, and nothing is lost."""

    @property
    def is_complete(self) -> bool:
        return self.in_dataset <= ROWS_READ

    @property
    def longest(self) -> int:
        return max(self.high, default=0)

    def rows_at(self, limit: int) -> int:
        """The rows when none may be longer than `limit`."""
        if not self.is_split or not self.read:
            return self.rows
        return round(sum(math.ceil(n / limit) for n in self.high) * self.rows / self.read)

    def total(self, limit: int) -> tuple[int, int]:
        """All tokens when no row may be longer than `limit`."""
        if not self.read:
            return 0, 0
        most = max(self.longest, limit) if self.is_split else limit
        low, high = (sum(min(n, most) for n in counts) for counts in (self.low, self.high))
        return round(low * self.rows / self.read), round(high * self.rows / self.read)

    def share_over(self, limit: int) -> float:
        """The share of the rows that may be longer than `limit`, and lose their end."""
        if self.is_split or not self.high:
            return 0.0
        return sum(n > limit for n in self.high) / len(self.high)


def count(texts: Iterable[str | None]) -> tuple[int, int]:
    low = high = 0.0
    for text in texts:
        letters = text or ""
        signs = 0 if letters.isascii() else sum(sign >= FIRST_SIGN for sign in letters)
        rest = len(letters) - signs
        low += LOW_TURN + rest / LOW_LETTERS + signs * LOW_SIGN
        high += HIGH_TURN + rest / HIGH_LETTERS + signs * HIGH_SIGN
    return round(low), round(high)


def _texts(messages: Iterable[Message]) -> Iterable[str | None]:
    for message in messages:
        yield message.content
        for call in message.tool_calls:
            yield f"{call.name} {call.arguments}"


def _of_answers(row: DatasetRow, *sides: Sequence[Message]) -> list[tuple[int, int]]:
    """The question with each of these answers."""
    low, high = count(_texts(row.messages))
    if row.tools:
        more = count([row.tools])
        low, high = low + more[0], high + more[1]
    answers = [count(_texts(side)) for side in sides if side] or [(0, 0)]
    return [(low + own[0], high + own[1]) for own in answers]


def _is_plain_text(row: DatasetRow) -> bool:
    """`training` sees it in the same way: docs/decisions/E14.9.md."""
    return len(row.messages) == 1 and row.messages[0].role == "assistant"


def texts_for(method: Method, row: DatasetRow) -> list[tuple[int, int]]:
    """What the model gets from this row, each with its question. Nothing when the method cannot
    use the row."""
    if row.kind is RowKind.PREFERENCE:
        return _of_answers(row, row.chosen, row.rejected) if method.compares else []
    if method is Method.CONTINUED_PRETRAINING:
        return _of_answers(row) if _is_plain_text(row) else []
    if _is_plain_text(row) or method in (Method.DPO, Method.ORPO):
        return []
    if row.purpose is RowPurpose.QUESTION and method in (Method.SFT, Method.KTO, Method.GRPO):
        return []  # It has no answer to learn from or to compare with.
    if method is Method.GRPO:
        # The model writes the answers itself. The one of the row is only for the graders.
        return _of_answers(replace(row, messages=row.messages[:-1]))
    if method is Method.DISTIL_ON_POLICY and row.messages[-1].role == "assistant":
        # The same, but a teacher scores the answers. Many rows have only a question.
        return _of_answers(replace(row, messages=row.messages[:-1]))
    return _of_answers(row)


class RowLengths:
    """Remembers the last few versions, because the same one is asked for again and again."""

    def __init__(self) -> None:
        self._kept: OrderedDict[tuple[str, Method], Lengths] = OrderedDict()
        self._lock = threading.Lock()

    def of(self, datasets: Datasets, version_id: str, method: Method = Method.SFT) -> Lengths:
        """Raises VersionNotFoundError."""
        key = version_id, method
        with self._lock:
            kept = self._kept.get(key)
            if kept is not None:
                self._kept.move_to_end(key)
                return kept
        version = datasets.get_version(version_id)
        lengths = _read(datasets, version, method)
        if version.state is VersionState.FROZEN:
            with self._lock:
                self._kept[key] = lengths
                while len(self._kept) > KEPT:
                    self._kept.popitem(last=False)
        return lengths


def _read(datasets: Datasets, version: DatasetVersion, method: Method) -> Lengths:
    low, high = array("I"), array("I")
    looked = rows = 0
    every: list[tuple[int, int]] = []
    for row in datasets.iter_rows(version.id, split=Split.TRAIN):
        if looked == ROWS_READ:
            break
        looked += 1
        found = texts_for(method, row)
        if not found and not rows:
            every.append(max(_of_answers(row, row.chosen, row.rejected)))
        # A pair is one row, but two for the method that learns from single answers.
        rows += len(found) if method is Method.KTO else bool(found)
        low.extend(one[0] for one in found)
        high.extend(one[1] for one in found)
    if not rows:
        # The run will be refused for another reason. The estimate must not be tiny until then.
        rows = looked
        low.extend(one[0] for one in every)
        high.extend(one[1] for one in every)
    in_dataset = max(version.rows_by_split.get(Split.TRAIN, 0), looked)
    return Lengths(
        rows=round(rows * in_dataset / looked) if looked else 0,
        read=rows,
        low=low,
        high=high,
        in_dataset=in_dataset,
        is_split=method is Method.CONTINUED_PRETRAINING,
    )

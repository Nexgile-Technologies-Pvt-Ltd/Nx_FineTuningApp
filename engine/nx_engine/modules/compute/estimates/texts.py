"""How long the rows of a dataset are, without the tokenizer of the model.

The tokenizer is in the add-on pack and in the files of the model, and both may still be
missing when somebody asks. So this counts letters, and answers with a low and a high number
of tokens. The worker counts exactly before the first step.
"""

from __future__ import annotations

import threading
from array import array
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass

from nx_engine.contracts.datasets import DatasetRow, Datasets, Message, Split, VersionState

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
    """The low and the high number of tokens for each row that was read."""

    rows: int
    """All rows of the training split, also those that were not read."""
    low: array[int]
    high: array[int]

    @property
    def is_complete(self) -> bool:
        return len(self.high) >= self.rows

    @property
    def longest(self) -> int:
        return max(self.high, default=0)

    def total(self, limit: int) -> tuple[int, int]:
        """All tokens when no row may be longer than `limit`."""
        read = len(self.high)
        if not read:
            return 0, 0
        low, high = (sum(min(n, limit) for n in counts) for counts in (self.low, self.high))
        return round(low * self.rows / read), round(high * self.rows / read)

    def share_over(self, limit: int) -> float:
        """The share of the rows that may be longer than `limit`."""
        return sum(n > limit for n in self.high) / len(self.high) if self.high else 0.0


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


def of_row(row: DatasetRow) -> tuple[int, int]:
    """For a preference row, the longer of its two sides."""
    low, high = count(_texts(row.messages))
    if row.tools:
        more = count([row.tools])
        low, high = low + more[0], high + more[1]
    sides = [count(_texts(side)) for side in (row.chosen, row.rejected) if side]
    if not sides:
        return low, high
    return low + max(side[0] for side in sides), high + max(side[1] for side in sides)


class RowLengths:
    """Remembers the last few versions, because the same one is asked for again and again."""

    def __init__(self) -> None:
        self._kept: OrderedDict[str, Lengths] = OrderedDict()
        self._lock = threading.Lock()

    def of(self, datasets: Datasets, version_id: str) -> Lengths:
        """Raises VersionNotFoundError."""
        with self._lock:
            kept = self._kept.get(version_id)
            if kept is not None:
                self._kept.move_to_end(version_id)
                return kept
        version = datasets.get_version(version_id)
        low, high = array("I"), array("I")
        for number, row in enumerate(datasets.iter_rows(version_id, split=Split.TRAIN)):
            if number == ROWS_READ:
                break
            tokens = of_row(row)
            low.append(tokens[0])
            high.append(tokens[1])
        rows = max(version.rows_by_split.get(Split.TRAIN, 0), len(high))
        lengths = Lengths(rows, low, high)
        if version.state is VersionState.FROZEN:
            with self._lock:
                self._kept[version_id] = lengths
                while len(self._kept) > KEPT:
                    self._kept.popitem(last=False)
        return lengths

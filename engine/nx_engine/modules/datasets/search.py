"""Find the passages that are closest to a question, among all passages of a project.

This is BM25, a search by words. It needs no model and gives the same result everywhere. A word
counts more when few passages have it, and more in a short passage than in a long one.

Only the words of the questions are looked up, so all questions are given at the start, and the
passages are read once. A word that very many passages share is dropped: it says nothing, and its
list would be long.
"""

from __future__ import annotations

import heapq
import math
from array import array
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from nx_engine.modules.datasets.similar import normalise

# The usual values, see docs/decisions/E11.5.md.
K1 = 1.2
B = 0.75
# Only the start of a word counts, so “deadline” and “deadlines” are the same (proposed).
STEM = 6
# A word in more passages than this is dropped, unless it is in fewer than half of them.
COMMON = 20_000


def words(text: str) -> list[str]:
    """The words of a text as the search sees them. Texts without spaces give pairs of characters."""
    found: list[str] = []
    for word in normalise(text).split():
        if any(_has_no_spaces(c) for c in word):
            found += [word[i : i + 2] for i in range(max(1, len(word) - 1))]
        else:
            found.append(word[:STEM])
    return found


def _has_no_spaces(character: str) -> bool:
    """Whether the character belongs to a script that does not put spaces between words."""
    code = ord(character)
    return (
        0x0E00 <= code <= 0x0EFF  # Thai, Lao
        or 0x1000 <= code <= 0x109F  # Burmese
        or 0x1780 <= code <= 0x17FF  # Khmer
        or 0x3040 <= code <= 0x30FF  # Hiragana, Katakana
        or 0x3400 <= code <= 0x9FFF  # Han
        or 0x20000 <= code <= 0x323AF
    )


@dataclass(frozen=True, slots=True)
class Hit:
    name: str
    score: float


class _Postings:
    """The passages that have one word, and how often."""

    __slots__ = ("counts", "dropped", "passages")

    def __init__(self) -> None:
        self.passages = array("I")
        self.counts = array("I")
        self.dropped = False


class Index:
    """All passages, as far as `questions` ask about them."""

    def __init__(self, questions: Iterable[str]) -> None:
        self._postings = {word: _Postings() for text in questions for word in words(text)}
        self._names: list[str] = []
        self._lengths = array("I")

    def __len__(self) -> int:
        return len(self._names)

    def add(self, name: str, text: str) -> None:
        found = words(text)
        number = len(self._names)
        self._names.append(name)
        self._lengths.append(len(found))
        for word, count in Counter(w for w in found if w in self._postings).items():
            postings = self._postings[word]
            if postings.dropped:
                continue
            postings.passages.append(number)
            postings.counts.append(count)
            if len(postings.passages) > COMMON and len(postings.passages) * 2 > number:
                postings.dropped = True
                postings.passages, postings.counts = array("I"), array("I")

    def nearest(self, question: str, count: int, *, first: Sequence[str] = ()) -> list[Hit]:
        """The `count` closest passages, the closest one first.

        `first` names passages that come before all others, whatever their words are.
        """
        total = len(self._names)
        if not total:
            return []
        average = sum(self._lengths) / total or 1.0
        scores: dict[int, float] = {}
        for word in dict.fromkeys(words(question)):
            postings = self._postings.get(word)
            if postings is None or not postings.passages:
                continue
            having = len(postings.passages)
            weight = math.log(1 + (total - having + 0.5) / (having + 0.5))
            for number, often in zip(postings.passages, postings.counts, strict=True):
                length = 1 - B + B * self._lengths[number] / average
                part = weight * often * (K1 + 1) / (often + K1 * length)
                scores[number] = scores.get(number, 0.0) + part
        ahead = set(first)
        best = heapq.nsmallest(
            count + len(ahead), scores.items(), key=lambda item: (-item[1], item[0])
        )
        known = [Hit(name, math.inf) for name in dict.fromkeys(first)]
        found = [Hit(self._names[n], score) for n, score in best if self._names[n] not in ahead]
        return (known + found)[:count]

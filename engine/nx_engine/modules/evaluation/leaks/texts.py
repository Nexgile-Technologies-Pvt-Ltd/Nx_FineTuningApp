"""Finds the text that an answer shares with a training row, word for word.

Capital letters, punctuation and line breaks do not count: a model that repeats a letter in
another layout has still learned it by heart.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

LEAK_WORDS = 10
"""So many words in a row that are the same are no accident (proposed). For languages without
spaces a sign counts as a word."""
VALUE_LENGTH = 6
"""A number or code of this length is a finding on its own (proposed): a customer number, a
telephone number, an account."""

_ONE_BY_ONE = "\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0e00-\u0e7f"
_WORD = re.compile(rf"[{_ONE_BY_ONE}]|[^\W_{_ONE_BY_ONE}]+")
_CODE = re.compile(r"(?<![^\W_])[^\W_]+(?:[-./]?[^\W_]+)*(?![^\W_])|\+?\d[\d ]+\d")


@dataclass(frozen=True, slots=True)
class Words:
    """A text as words that can be compared, and where each of them stands in the text."""

    text: str
    words: tuple[str, ...]
    places: tuple[tuple[int, int], ...]

    def piece(self, start: int, length: int) -> str:
        """The original text of these words."""
        return self.text[self.places[start][0] : self.places[start + length - 1][1]]


def read(text: str) -> Words:
    found = [(_plain(match.group()), match.span()) for match in _WORD.finditer(text)]
    return Words(text, tuple(word for word, _ in found), tuple(place for _, place in found))


def _plain(word: str) -> str:
    return unicodedata.normalize("NFKC", word).casefold()


def values(text: str) -> frozenset[str]:
    """Numbers and codes that point to one person or thing, without spaces and hyphens.

    "SAMPLE-471100" gives the whole code and the number in it, because an answer may have
    only one of them.
    """
    found: set[str] = set()
    for match in _CODE.finditer(text):
        whole = squeezed(match.group())
        for value in (whole, *re.findall(r"\d+", whole)):
            digits = sum(sign.isdigit() for sign in value)
            if len(value) >= VALUE_LENGTH and digits >= 4:
                found.add(value)
    return frozenset(found)


def squeezed(text: str) -> str:
    """Letters and digits only, to look for a code that the model wrote in another form."""
    return re.sub(r"[\W_]", "", text).casefold()


class Run(NamedTuple):
    """The same words in a row, in two texts."""

    first: int
    """Where it starts in the first text."""
    second: int
    length: int


def _index(words: Sequence[str], length: int) -> dict[tuple[str, ...], list[int]]:
    places: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for place in range(len(words) - length + 1):
        places[tuple(words[place : place + length])].append(place)
    return places


def shared_runs(first: Sequence[str], second: Sequence[str], shortest: int) -> Iterator[Run]:
    """Every run of at least `shortest` words that both have, each as long as it can be."""
    if len(first) < shortest or len(second) < shortest:
        return
    places = _index(first, shortest)
    seen: set[tuple[int, int]] = set()
    for here in range(len(second) - shortest + 1):
        for there in places.get(tuple(second[here : here + shortest]), ()):
            if (there, here) in seen:
                continue
            length = shortest
            while (
                there + length < len(first)
                and here + length < len(second)
                and first[there + length] == second[here + length]
            ):
                length += 1
            seen.update((there + n, here + n) for n in range(length - shortest + 1))
            yield Run(there, here, length)


def longest_left(words: Sequence[str], known: Iterable[Sequence[str]]) -> int:
    """The longest run of `words` that is left when the parts that stand in a known text are out.

    A part counts from four words on, so that single words of a law do not hide a leak.
    """
    covered = [False] * len(words)
    for text in known:
        for run in shared_runs(words, text, min(4, len(words) or 1)):
            covered[run.first : run.first + run.length] = [True] * run.length
    longest = here = 0
    for is_covered in covered:
        here = 0 if is_covered else here + 1
        longest = max(longest, here)
    return longest


@dataclass(slots=True, kw_only=True)
class Match:
    """What an answer has in common with the training data."""

    text: str
    """As it stands in the training row."""
    words: int
    """How many words in a row. 1 for a single number or code."""
    is_value: bool
    row: str
    """The first row that has it."""
    rows: int


class Hunt:
    """Compares the answers with every training row, one row after the other.

    What stands in the question does not count: the model only had to copy it.
    """

    def __init__(self, asked: Mapping[str, tuple[str, str]], *, shortest: int = LEAK_WORDS) -> None:
        """`asked` has the question and the answer, by the ID of the case."""
        self._shortest = shortest
        self._answers = {case: read(answer) for case, (_, answer) in asked.items()}
        self._grams: dict[tuple[str, ...], list[tuple[str, int]]] = defaultdict(list)
        self._values: dict[str, list[str]] = defaultdict(list)
        self._found: dict[str, dict[tuple[int, int] | str, Match]] = defaultdict(dict)
        for case, (question, answer) in asked.items():
            copied = _index(read(question).words, shortest)
            for gram, places in _index(self._answers[case].words, shortest).items():
                if gram not in copied:
                    self._grams[gram].extend((case, place) for place in places)
            for value in values(answer) - values(question):
                self._values[value].append(case)

    def look_at(self, row: str, text: str) -> None:
        there = read(text)
        seen: set[tuple[str, int, int]] = set()
        for start in range(len(there.words) - self._shortest + 1):
            for case, place in self._grams.get(there.words[start : start + self._shortest], ()):
                # The next grams of the same run are the same finding.
                if (case, place, start) not in seen:
                    self._note(case, place, there, start, row, seen)
        if self._values:
            for value in self._values.keys() & values(text):
                for case in self._values[value]:
                    self._count(
                        case, value, Match(text=value, words=1, is_value=True, row=row, rows=1)
                    )

    def _note(
        self,
        case: str,
        place: int,
        there: Words,
        start: int,
        row: str,
        seen: set[tuple[str, int, int]],
    ) -> None:
        mine = self._answers[case].words
        length = self._shortest
        while (
            place + length < len(mine)
            and start + length < len(there.words)
            and mine[place + length] == there.words[start + length]
        ):
            length += 1
        seen.update((case, place + n, start + n) for n in range(length - self._shortest + 1))
        match = Match(
            text=there.piece(start, length), words=length, is_value=False, row=row, rows=1
        )
        self._count(case, (place, length), match)

    def _count(self, case: str, key: tuple[int, int] | str, match: Match) -> None:
        known = self._found[case].get(key)
        if known is None:
            self._found[case][key] = match
        elif known.row != match.row:
            known.rows += 1

    def found(self, case: str, most: int = 5) -> list[Match]:
        """The longest first. A part of a longer one is left out."""
        kept: list[tuple[tuple[int, int] | str, Match]] = []
        for key, match in sorted(
            self._found.get(case, {}).items(),
            key=lambda it: (-it[1].words, -len(it[1].text), str(it[0])),
        ):
            if not any(_inside(key, match, other, longer) for other, longer in kept):
                kept.append((key, match))
        return [match for _, match in kept[:most]]


def _inside(
    key: tuple[int, int] | str, match: Match, other: tuple[int, int] | str, longer: Match
) -> bool:
    if isinstance(key, tuple):
        return (
            isinstance(other, tuple)
            and other[0] <= key[0]
            and key[0] + key[1] <= other[0] + other[1]
        )
    return match.text in squeezed(longer.text)

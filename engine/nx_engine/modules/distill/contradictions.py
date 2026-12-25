"""Finds answers of different teachers that do not go together (DST-13).

Two teachers can get nearly the same prompt, because it stands in two categories. When they say
different things, the student learns both. Nobody here decides who is right: the pairs are listed,
for a person to look at.

No model is asked. The rules see numbers, "yes" and "no", and very short answers. They do not see
two long answers that say opposite things in other words.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from math import ceil

from pydantic import BaseModel, ConfigDict

ALIKE = 0.7
"""Two prompts are nearly the same when this share of their different words is in both, and when
they have the same numbers (proposed)."""
SHORT = 4
"""An answer with so few words is a label or a name, so another one means something else
(proposed)."""
COMPARED = 200
"""One prompt is compared with so many others that share a rare word with it. More of them come
from a template, and only differ in a name (proposed)."""
MOST = 100
"""So many pairs are kept. All of them are counted."""

_WORDS = re.compile(r"[^\W_]+(?:[.,:/-]\d+)*")
_YES = frozenset({"yes", "ja", "oui", "sí", "si", "sì", "sim"})
_NO = frozenset({"no", "nein", "nee", "non", "não"})


class Contradiction(BaseModel):
    """Two kept answers, by the place of their prompts and the number of their samples."""

    model_config = ConfigDict(frozen=True)

    first: tuple[int, int]
    second: tuple[int, int]


@dataclass(frozen=True, slots=True, kw_only=True)
class Said:
    """One kept answer to one prompt."""

    place: int
    sample: int
    teacher_id: str
    prompt: str
    answer: str


def words_of(text: str) -> list[str]:
    return _WORDS.findall(unicodedata.normalize("NFKC", text).casefold())


def numbers_in(words: Iterable[str]) -> Counter[str]:
    return Counter(word for word in words if any(letter.isdigit() for letter in word))


def differ(first: str, second: str) -> bool:
    """Whether the two answers say different things, as far as fixed rules can tell."""
    one, other = words_of(first), words_of(second)
    if one == other or not one or not other:
        return False
    if (one[0] in _YES and other[0] in _NO) or (one[0] in _NO and other[0] in _YES):
        return True
    here, there = set(numbers_in(one)), set(numbers_in(other))
    if here and there:
        # One of them can say more than the other. Then nothing is wrong.
        return not (here <= there or there <= here)
    return len(one) <= SHORT and len(other) <= SHORT


def contradictions(said: Sequence[Said]) -> tuple[list[Contradiction], int]:
    """The first `MOST` pairs, and how many there are."""
    found: list[Contradiction] = []
    count = 0
    for one, other in alike(said):
        if differ(one.answer, other.answer):
            count += 1
            if len(found) < MOST:
                found.append(
                    Contradiction(first=(one.place, one.sample), second=(other.place, other.sample))
                )
    return found, count


def alike(said: Sequence[Said]) -> Iterator[tuple[Said, Said]]:
    """Every pair from two teachers whose prompts are nearly the same.

    Two sets of words can only have so much in common when one of the rarest words of the first is
    also one of the rarest of the second. So most pairs are never compared (R. Bayardo, Y. Ma and
    R. Srikant, "Scaling up all pairs similarity search", WWW 2007).
    """
    texts = {one.place: words_of(one.prompt) for one in said}
    sets = {place: frozenset(words) for place, words in texts.items()}
    numbers = {place: numbers_in(words) for place, words in texts.items()}
    often = Counter(word for words in sets.values() for word in words)
    waiting: dict[tuple[str, frozenset[tuple[str, int]]], list[Said]] = {}
    for one in said:
        mine, same = sets[one.place], frozenset(numbers[one.place].items())
        rare = sorted(mine, key=lambda word: (often[word], word))
        seen: set[tuple[int, int]] = set()
        for word in rare[: len(rare) - ceil(ALIKE * len(rare)) + 1]:
            there = waiting.setdefault((word, same), [])
            for other in there[-COMPARED:]:
                key = (other.place, other.sample)
                if other.teacher_id == one.teacher_id or key in seen:
                    continue
                seen.add(key)
                if _share(mine, sets[other.place]):
                    yield other, one
            there.append(one)


def _share(one: frozenset[str], other: frozenset[str]) -> bool:
    return len(one & other) >= ALIKE * len(one | other)

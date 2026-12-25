"""Finds the names of the map in the chunks."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from .terms import fold, words_with_places

FULL = 5
"""A sentence with fewer words is often a heading or an item of a list."""


@dataclass(frozen=True, slots=True)
class Place:
    """Where a name stands in a text."""

    key: str
    start: int
    end: int


class Finder:
    """All names at once, so that a text is read only once, however many names there are."""

    def __init__(self, names: Iterable[tuple[str, str]]) -> None:
        """`names` has a key and a text. More than one name can have the same key."""
        self._by_first: defaultdict[str, dict[tuple[str, ...], list[str]]] = defaultdict(dict)
        for key, text in names:
            words = fold(text)
            if words:
                keys = self._by_first[words[0]].setdefault(words, [])
                if key not in keys:
                    keys.append(key)

    def find(self, text: str) -> list[Place]:
        """Every place. Of two names that begin at the same word, both count: "claim" and "claim form"."""
        words = words_with_places(text)
        found: list[Place] = []
        for at, (word, start, _) in enumerate(words):
            for wanted, keys in self._by_first.get(word, {}).items():
                end = at + len(wanted)
                if tuple(it[0] for it in words[at:end]) == wanted:
                    found += [Place(key, start, words[end - 1][2]) for key in keys]
        return found


@dataclass(slots=True)
class Meaning:
    """The words around a term that tell it from another term with the same name."""

    words: Counter[str] = field(default_factory=Counter)

    @classmethod
    def of(cls, texts: Iterable[str]) -> Meaning:
        return cls(Counter(word for text in texts for word in fold(text) if len(word) > 3))


def choose_meaning(keys: Collection[str], text: str, meanings: Mapping[str, Meaning]) -> list[str]:
    """Which of these terms with the same name the text speaks of. All of them when nothing tells them apart."""
    if len(keys) < 2:
        return list(keys)
    here = set(fold(text))
    scores = {key: len(here & meanings[key].words.keys()) for key in keys if key in meanings}
    best = max(scores.values(), default=0)
    if best == 0:
        return list(keys)
    return [key for key, score in scores.items() if score == best]


def sentences_with(text: str, places: Sequence[Place], sentences: Iterable[tuple[int, int]]) -> str:
    """The sentences from the first to the last of these places. This is what a person reads as the source."""
    if not places:
        return ""
    first, last = min(it.start for it in places), max(it.end for it in places)
    inside = [(start, end) for start, end in sentences if end > first and start < last]
    return text[inside[0][0] : inside[-1][1]].strip() if inside else text[first:last]


def best_sentence(
    text: str, places: Sequence[Place], sentences: Sequence[tuple[int, int]], meaning: str = ""
) -> str:
    """The sentence with one of these places that says the most: words of the meaning, and not only a heading."""
    wanted = set(fold(meaning))
    said = dict.fromkeys(sentences_with(text, [place], sentences) for place in places)

    def worth(sentence: str) -> tuple[int, bool]:
        words = fold(sentence)
        return len(wanted & set(words)), len(words) >= FULL

    return max(said, key=worth, default="")


def nearest(ones: Sequence[Place], twos: Sequence[Place]) -> tuple[Place, Place] | None:
    """The two places that stand closest together."""
    pairs: Iterator[tuple[Place, Place]] = ((one, two) for one in ones for two in twos)
    return min(pairs, key=lambda it: abs(it[0].start - it[1].start), default=None)

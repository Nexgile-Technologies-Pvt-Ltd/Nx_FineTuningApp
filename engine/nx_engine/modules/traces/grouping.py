"""Groups texts that mean nearly the same (TRC-7).

It gets the vectors of an embedding model, and gives the same groups for the same vectors: there
is no chance in it. How the numbers below were chosen, and how many cases land in the right
group, is in ``docs/decisions/E09.4.md``.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil, log
from typing import Any

import numpy as np
from numpy.typing import NDArray

type Vectors = NDArray[np.float32]

SMALLEST = 5
"""Cases in a group (proposed). With many cases, a group needs one in a hundred of them."""
_ALIKE_AT_FIRST = 0.45
"""How near two groups are before anything is taken away from the vectors."""
_ALIKE = 0.15
_FITS = 0.25
"""How near a case is to the middle of its group. Below, it fits nowhere."""
_FITS_LATER = 0.35
"""The same for a case that comes later. There can be new themes that nobody has found yet, and
their cases must not land in the old ones."""
_SMALLEST_PART = 3
_ALIKE_PART = 0.02
_FITS_PART = 0.1
_ROUNDS = 5


@dataclass(frozen=True, slots=True)
class Groups:
    members: tuple[tuple[int, ...], ...]
    """The places of the cases of each group, the largest group first. In each group, the case
    that stands best for it comes first."""
    others: tuple[int, ...]
    """The cases that fit nowhere."""
    shape: Shape


@dataclass(frozen=True, slots=True)
class Shape:
    """Where the groups are, to find the one of a new case."""

    middle: Vectors
    """What is taken away from a vector before it is compared."""
    centres: Vectors
    """One row for each group."""
    fits: float
    """How near a case has to be to the centre of a group."""

    def to_bytes(self) -> bytes:
        rows = np.vstack([self.middle[None], self.centres])
        return np.concatenate([[self.fits], rows.ravel()]).astype("<f4").tobytes()

    @classmethod
    def from_bytes(cls, data: bytes, dimensions: int) -> Shape:
        numbers = np.frombuffer(data, "<f4").astype(np.float32)
        rows = numbers[1:].reshape(-1, dimensions)
        return cls(middle=rows[0], centres=rows[1:], fits=float(numbers[0]))


def group(vectors: Vectors) -> Groups:
    """Finds the themes."""
    count = len(vectors)
    given = _unit(vectors)
    # All questions to one agent resemble each other. Without that common part, the themes lie
    # further apart. Each first group counts once, so that a theme with nearly all of the cases
    # does not count as the common part.
    first = _together(given @ given.T, _ALIKE_AT_FIRST)
    smallest = max(SMALLEST, ceil(count / 100))
    if len(first) == 1:
        # Everything is one theme, and nothing would be left of it without the common part.
        nothing = np.zeros(given.shape[1], np.float32)
        typical = float(np.median(given @ _centre(given, range(count))))
        return _groups(given, nothing, (_ALIKE_AT_FIRST, _ALIKE_AT_FIRST), 0.8 * typical, smallest)
    middle = _unit(np.stack([given[places].mean(axis=0) for places in first])).mean(axis=0)
    return _groups(given, middle, (_ALIKE, _FITS), _FITS_LATER, smallest)


def split(vectors: Vectors) -> Groups:
    """Finds what is different inside one theme. It is less sure than ``group``."""
    given = _unit(vectors)
    near = (_ALIKE_PART, _FITS_PART)
    return _groups(given, given.mean(axis=0), near, _FITS_PART, _SMALLEST_PART)


def nearest(vectors: Vectors, shape: Shape) -> list[int | None]:
    """The group that each of some new cases belongs to. None: it fits nowhere."""
    if not len(shape.centres) or not len(vectors):
        return [None] * len(vectors)
    near = _unit(_unit(vectors) - shape.middle) @ shape.centres.T
    best = near.argmax(axis=1)
    return [
        int(place) if near[row, place] >= shape.fits else None for row, place in enumerate(best)
    ]


def _groups(
    given: Vectors, middle: Vectors, near: tuple[float, float], fits_later: float, smallest: int
) -> Groups:
    alike, fits = near
    own = _unit(given - middle)
    found = [it for it in _together(own @ own.T, alike) if len(it) >= smallest]
    found = _settled(own, found, fits, smallest)
    ordered = []
    for places in sorted(found, key=lambda it: (-len(it), it[0])):
        order = np.argsort(-(own[places] @ _centre(own, places)), kind="stable")
        ordered.append(tuple(places[place] for place in order))
    grouped = {place for places in ordered for place in places}
    centres = [_centre(own, list(places)) for places in ordered]
    return Groups(
        members=tuple(ordered),
        others=tuple(place for place in range(len(given)) if place not in grouped),
        shape=Shape(
            middle=middle,
            centres=np.stack(centres) if centres else np.zeros((0, given.shape[1]), np.float32),
            fits=fits_later,
        ),
    )


def _settled(own: Vectors, found: list[list[int]], fits: float, smallest: int) -> list[list[int]]:
    """Each case goes to the group whose middle is nearest, or to none."""
    everybody = np.arange(len(own))
    for _ in range(_ROUNDS):
        if not found:
            break
        sums = np.stack([own[places].sum(axis=0) for places in found])
        near = own @ _unit(sums).T
        for number, places in enumerate(found):
            # A case does not count for the middle that it is compared with.
            without = _unit(sums[number] - own[places])
            near[places, number] = np.einsum("ij,ij->i", own[places], without)
        best = near.argmax(axis=1)
        is_in = near[everybody, best] >= fits
        now = [np.flatnonzero(is_in & (best == number)).tolist() for number in range(len(found))]
        now = [places for places in now if len(places) >= smallest]
        if now == found:
            break
        found = now
    return found


def _together(alike: Vectors, least: float) -> list[list[int]]:
    """Joins the two nearest groups again and again, while they are at least this near: the mean
    of all pairs between them. It follows chains of nearest neighbours, which gives the same
    groups as a search for the nearest pair in each step, and is much faster."""
    count = len(alike)
    near = alike.astype(np.float32, copy=True)
    np.fill_diagonal(near, -np.inf)
    size = np.ones(count, np.float32)
    is_there = np.ones(count, bool)
    joined: list[tuple[int, int]] = []
    chain: list[int] = []
    for _ in range(count - 1):
        if not chain:
            chain.append(int(is_there.argmax()))
        while True:
            row = near[chain[-1]]
            best = int(row.argmax())
            if len(chain) > 1 and row[chain[-2]] >= row[best]:
                break
            chain.append(best)
        one, two = sorted((chain.pop(), chain.pop()))
        if near[one, two] >= least:
            joined.append((one, two))
        both = (size[one] * near[one] + size[two] * near[two]) / (size[one] + size[two])
        near[one], near[:, one] = both, both
        near[one, one] = near[two] = near[:, two] = -np.inf
        size[one] += size[two]
        is_there[two] = False
    root = list(range(count))
    for one, two in joined:
        first, second = sorted((_root(root, one), _root(root, two)))
        root[second] = first
    groups: dict[int, list[int]] = {}
    for place in range(count):
        groups.setdefault(_root(root, place), []).append(place)
    return list(groups.values())


def _root(root: list[int], place: int) -> int:
    while root[place] != place:
        place = root[place]
    return place


def _centre(own: Vectors, places: Sequence[int]) -> Vectors:
    centre: Vectors = _unit(own[list(places)].sum(axis=0, keepdims=True))[0]
    return centre


def _unit(vectors: NDArray[Any]) -> Vectors:
    """All of them with the length 1. What is left of two equal vectors is only the error of the
    calculation, so it becomes nothing."""
    length = np.linalg.norm(vectors, axis=1, keepdims=True)
    unit: Vectors = np.where(length > 1e-3, vectors / np.maximum(length, 1e-3), 0)
    return unit.astype(np.float32)


# Names

_WORD = re.compile(r"[^\W\d_]{3,}")
_WORDS_IN_NAME = 3
#: Words that say nothing about a theme: English, German, French, Spanish, Italian, Dutch.
_EMPTY_WORDS = frozenset(
    [
        "about",
        "after",
        "again",
        "all",
        "also",
        "always",
        "and",
        "any",
        "are",
        "because",
        "been",
        "before",
        "being",
        "but",
        "can",
        "cannot",
        "could",
        "did",
        "does",
        "doing",
        "done",
        "dont",
        "even",
        "for",
        "from",
        "get",
        "gets",
        "give",
        "got",
        "had",
        "has",
        "have",
        "here",
        "how",
        "into",
        "its",
        "just",
        "like",
        "make",
        "many",
        "may",
        "might",
        "more",
        "most",
        "much",
        "must",
        "need",
        "not",
        "now",
        "off",
        "once",
        "one",
        "only",
        "other",
        "our",
        "out",
        "over",
        "please",
        "same",
        "shall",
        "she",
        "should",
        "some",
        "still",
        "such",
        "take",
        "tell",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "thing",
        "things",
        "this",
        "those",
        "through",
        "too",
        "try",
        "under",
        "until",
        "use",
        "very",
        "want",
        "was",
        "way",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "within",
        "without",
        "would",
        "yes",
        "yet",
        "you",
        "your",
        "sample",
        "aber",
        "alle",
        "als",
        "auch",
        "auf",
        "aus",
        "bei",
        "bin",
        "bis",
        "bitte",
        "brauche",
        "das",
        "dass",
        "dein",
        "dem",
        "den",
        "der",
        "des",
        "die",
        "diese",
        "doch",
        "ein",
        "eine",
        "einem",
        "einen",
        "einer",
        "eines",
        "entschuldigung",
        "er",
        "es",
        "für",
        "gibt",
        "haben",
        "habe",
        "hat",
        "hier",
        "ich",
        "ihr",
        "ihre",
        "ihren",
        "ist",
        "kann",
        "keine",
        "man",
        "mein",
        "meine",
        "meinen",
        "meiner",
        "mich",
        "mir",
        "mit",
        "nach",
        "nicht",
        "noch",
        "nur",
        "oder",
        "ohne",
        "schon",
        "sehr",
        "sein",
        "seit",
        "sich",
        "sie",
        "sind",
        "und",
        "uns",
        "unser",
        "von",
        "vor",
        "wann",
        "warum",
        "was",
        "weil",
        "welche",
        "welcher",
        "wenn",
        "wer",
        "werden",
        "wie",
        "wir",
        "wird",
        "wo",
        "zum",
        "zur",
        "über",
        "avec",
        "aux",
        "bonjour",
        "cette",
        "comment",
        "dans",
        "des",
        "donc",
        "elle",
        "est",
        "être",
        "faire",
        "fait",
        "les",
        "leur",
        "mais",
        "mes",
        "mon",
        "nos",
        "notre",
        "nous",
        "pas",
        "peut",
        "plus",
        "pour",
        "pourquoi",
        "quand",
        "que",
        "quel",
        "quelle",
        "qui",
        "sans",
        "ses",
        "son",
        "sont",
        "sur",
        "tout",
        "une",
        "votre",
        "vous",
        "como",
        "con",
        "cual",
        "cuando",
        "del",
        "desde",
        "donde",
        "esta",
        "este",
        "esto",
        "hay",
        "las",
        "los",
        "más",
        "mis",
        "muy",
        "para",
        "pero",
        "por",
        "porque",
        "puede",
        "puedo",
        "qué",
        "según",
        "sin",
        "sobre",
        "son",
        "una",
        "uno",
        "usted",
        "che",
        "chi",
        "come",
        "cosa",
        "della",
        "delle",
        "dove",
        "gli",
        "non",
        "perché",
        "più",
        "posso",
        "quale",
        "quando",
        "sono",
        "suo",
        "een",
        "het",
        "hoe",
        "ik",
        "kan",
        "mijn",
        "naar",
        "niet",
        "ook",
        "van",
        "voor",
        "waar",
        "wat",
        "zijn",
    ]
)


def names_of(texts: Sequence[str], members: Sequence[Sequence[int]]) -> list[tuple[str, ...]]:
    """Up to three words for each group: those that are in many of its texts, and in few others."""
    words = [{it for it in _WORD.findall(text.casefold())} - _EMPTY_WORDS for text in texts]
    everywhere = Counter(word for mine in words for word in mine)
    found = []
    for places in members:
        here = Counter(word for place in places for word in words[place])
        elsewhere = max(len(texts) - len(places), 1)
        weight = {
            word: count
            / len(places)
            * log((count / len(places) + 0.02) / ((everywhere[word] - count) / elsewhere + 0.02))
            for word, count in here.items()
            if count > 1
        }
        best = sorted((it for it in weight if weight[it] > 0), key=lambda it: (-weight[it], it))
        found.append(tuple(best[:_WORDS_IN_NAME]))
    return found

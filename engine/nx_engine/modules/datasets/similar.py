"""Find texts that are the same or nearly the same.

Each text gets these marks:

* a **key**: a hash of the text without differences in case, spaces and punctuation. Equal
  keys mean the same text.
* a **sketch**: 64 numbers of 16 bits (MinHash over groups of five characters). The share of
  equal numbers estimates how much two texts overlap. The 128 bytes also read as 16 numbers
  of 64 bits, and two texts are compared only when at least one of those is equal. That
  finds 99.9% of the pairs with 80% overlap, and skips nearly all others.
* a hash of its **numbers** and one byte for each longer **word**, which tell similar
  questions apart that differ in just that.

No mark can be turned back into the text, so they can also be kept for blind test cases.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Self

import numpy as np
from numpy.typing import NDArray

SIZE = 5
NUMBERS = 64
BANDS = NUMBERS // 4
SKETCH_BYTES = NUMBERS * 2

# From this share of common character groups on, two questions count as near copies (proposed).
NEAR_COPY = 0.8

type Sketches = NDArray[np.uint16]
type Hashes = NDArray[np.uint64]

_NOT_A_WORD = re.compile(r"[\W_]+")
_DIGITS = re.compile(r"\d+(?:[.,]\d+)*")

# Fixed, so that a stored sketch stays comparable with a new one.
_random = np.random.Generator(np.random.PCG64(20261225))
_FACTORS = _random.integers(1, 2**63, NUMBERS, dtype=np.uint64) * np.uint64(2) + np.uint64(1)
_OFFSETS = _random.integers(0, 2**63, NUMBERS, dtype=np.uint64)
_POWERS = _random.integers(1, 2**63, SIZE, dtype=np.uint64) * np.uint64(2) + np.uint64(1)


def normalise(text: str) -> str:
    """Lower case, one space between words, no punctuation, one form for each character."""
    return _NOT_A_WORD.sub(" ", unicodedata.normalize("NFKC", text).casefold()).strip()


def text_key(text: str) -> bytes:
    return hashlib.sha256(normalise(text).encode("utf-8", "surrogatepass")).digest()[:16]


def numbers_key(text: str) -> bytes:
    """A hash of the numbers in a text. “Over 1,000” and “over 5,000” are not copies."""
    found = sorted(_DIGITS.findall(unicodedata.normalize("NFKC", text)))
    return hashlib.sha256(" ".join(found).encode()).digest()[:8]


def _characters(texts: Sequence[str]) -> tuple[NDArray[np.uint32], NDArray[np.int64]]:
    """All texts behind one another, and where each one starts."""
    # A short text is filled up, so that each one has at least one group.
    padded = [normalise(t).ljust(SIZE, "\x00") for t in texts]
    joined = "".join(padded).encode("utf-32-le", "surrogatepass")
    lengths = np.fromiter((len(p) for p in padded), dtype=np.int64, count=len(padded))
    starts = np.concatenate(([0], np.cumsum(lengths)))
    return np.frombuffer(joined, dtype=np.uint32), starts


def _groups(characters: NDArray[np.uint32], starts: NDArray[np.int64]) -> tuple[Hashes, Hashes]:
    """A hash for each group of characters that lies inside one text, and the new starts."""
    wide = characters.astype(np.uint64)
    total = len(wide) - SIZE + 1
    hashes = np.zeros(total, dtype=np.uint64)
    for place in range(SIZE):
        hashes += wide[place : place + total] * _POWERS[place]
    hashes ^= hashes >> np.uint64(31)
    inside = np.ones(total, dtype=bool)
    for start in starts[1:-1]:
        inside[start - SIZE + 1 : start] = False
    counts = np.diff(starts) - SIZE + 1
    return hashes[inside], np.concatenate(([0], np.cumsum(counts)[:-1])).astype(np.uint64)


def sketch(texts: Sequence[str]) -> Sketches:
    """One row of 64 numbers for each text."""
    if not texts:
        return np.empty((0, NUMBERS), dtype=np.uint16)
    hashes, starts = _groups(*_characters(texts))
    out = np.empty((len(texts), NUMBERS), dtype=np.uint16)
    for number in range(NUMBERS):
        mixed = (hashes * _FACTORS[number] + _OFFSETS[number]) >> np.uint64(24)
        smallest = np.minimum.reduceat(mixed, starts.astype(np.intp))
        out[:, number] = (smallest & np.uint64(0xFFFF)).astype(np.uint16)
    return out


def similarity(first: str, second: str) -> float:
    """The exact share of common groups of characters, between 0 and 1."""
    a, b = (set(_groups(*_characters([t]))[0].tolist()) for t in (first, second))
    return len(a & b) / len(a | b)


def words_mark(text: str) -> bytes:
    """One byte for each longer word, in a fixed order.

    Only the start of a word counts, so “claim” and “claims” are the same. One byte is too
    little to find the word again. Words of up to three letters say little, and long runs
    are texts without spaces, such as Japanese. Neither gets a byte.
    """
    return bytes(
        sorted(
            hashlib.sha256(word[:5].encode("utf-8", "surrogatepass")).digest()[0]
            for word in normalise(text).split()
            if 3 < len(word) <= 24
        )
    )


def same_question(first: bytes, second: bytes) -> bool:
    """Confirm with two `words_mark` values that two similar texts ask the same.

    “… a water damage claim” and “… a fire damage claim” have most characters in common and
    are different questions. So two texts are copies when words were only added on one side,
    but not when a word was replaced by another one.
    """
    a, b = Counter(first), Counter(second)
    return not ((a - b) and (b - a))


def to_bytes(row: NDArray[np.uint16]) -> bytes:
    return row.tobytes()


def from_bytes(rows: Sequence[bytes]) -> Sketches:
    return np.frombuffer(b"".join(rows), dtype=np.uint16).reshape(len(rows), NUMBERS)


@dataclass(frozen=True, slots=True)
class Marks:
    """The marks of many texts, side by side."""

    sketches: Sketches
    numbers: list[bytes]
    words: list[bytes]
    # The numbers as one integer, a hash of the word marks, and how many words there are.
    number_codes: NDArray[np.uint64]
    word_codes: NDArray[np.uint64]
    word_counts: NDArray[np.int64]
    # One bit for each word mark that a text has: four integers with 256 bits.
    word_sets: NDArray[np.uint64]

    @classmethod
    def of(
        cls, sketches: Sequence[bytes], numbers: Sequence[bytes], words: Sequence[bytes]
    ) -> Self:
        codes = b"".join(hashlib.blake2b(w, digest_size=8).digest() for w in words)
        counts = np.fromiter(map(len, words), np.int64, count=len(words))
        marks = np.frombuffer(b"".join(words), dtype=np.uint8)
        owners = np.repeat(np.arange(len(words)), counts)
        word_sets = np.zeros((len(words), 4), dtype=np.uint64)
        bits = np.uint64(1) << (marks & 63).astype(np.uint64)
        np.bitwise_or.at(word_sets, (owners, marks >> 6), bits)
        return cls(
            sketches=from_bytes(sketches),
            numbers=list(numbers),
            words=list(words),
            number_codes=np.frombuffer(b"".join(numbers), dtype=np.uint64),
            word_codes=np.frombuffer(codes, dtype=np.uint64),
            word_counts=counts,
            word_sets=word_sets,
        )

    def take(self, places: Sequence[int]) -> Marks:
        return Marks(
            sketches=self.sketches[places],
            numbers=[self.numbers[i] for i in places],
            words=[self.words[i] for i in places],
            number_codes=self.number_codes[places],
            word_codes=self.word_codes[places],
            word_counts=self.word_counts[places],
            word_sets=self.word_sets[places],
        )

    def __len__(self) -> int:
        return len(self.words)

    def bands(self) -> NDArray[np.uint64]:
        """Two near copies have at least one of these in common, and it includes the numbers."""
        cut = np.ascontiguousarray(self.sketches).view(np.uint64).reshape(len(self), BANDS)
        mixed: NDArray[np.uint64] = cut * _FACTORS[0] + self.number_codes[:, None]
        return mixed


def _may_be_same(
    mine: Marks, own: NDArray[np.int64], others: Marks, other: NDArray[np.int64]
) -> NDArray[np.bool_]:
    """A quick look before `same_question`, for many pairs at once.

    Of two copies, one has all the words of the other. So they have the same words, or one
    has more words and also every kind of word that the other one has.
    """
    may: NDArray[np.bool_] = mine.word_codes[own] == others.word_codes[other]
    rest = np.flatnonzero(~may & (mine.word_counts[own] != others.word_counts[other]))
    a, b = mine.word_sets[own[rest]], others.word_sets[other[rest]]
    may[rest] = ~(a & ~b).any(axis=1) | ~(b & ~a).any(axis=1)
    return may


class Finder:
    """Holds one set of marks in memory and finds the near copies of others."""

    def __init__(self, marks: Marks) -> None:
        self._marks = marks
        bands = marks.bands()
        self._order = np.argsort(bands, axis=0, kind="stable")
        self._sorted = np.take_along_axis(bands, self._order, axis=0)
        # False when there were more pairs to look at than `most`. Some may be missing then.
        self.complete = True

    def near(
        self,
        others: Marks,
        threshold: float = NEAR_COPY,
        *,
        most: int = 100_000_000,
        step: int = 2_000_000,
    ) -> Iterator[tuple[int, int, float]]:
        """Yield `(own index, other index, estimated similarity)` of each pair of near copies.

        Questions that were made from one pattern share most of their characters, so there can
        be a pair to look at for nearly every two of them. They are looked at `step` at a time
        to save memory, and no more than `most` in all.
        """
        mine = self._marks
        if not len(mine) or not len(others):
            return
        bands = others.bands()
        found: list[NDArray[np.int64]] = []
        looked_at = 0
        for band in range(BANDS):
            column = self._sorted[:, band]
            left = np.searchsorted(column, bands[:, band], side="left")
            counts = np.searchsorted(column, bands[:, band], side="right") - left
            ends = np.cumsum(counts)
            first = 0
            while first < len(others):
                before = int(ends[first - 1]) if first else 0
                last = max(int(np.searchsorted(ends, before + step, side="right")), first + 1)
                total = int(ends[last - 1]) - before
                if total:
                    if looked_at + total > most:
                        self.complete = False
                        break
                    looked_at += total
                    part = counts[first:last]
                    other = np.repeat(np.arange(first, last), part)
                    within = np.arange(total) - np.repeat(np.cumsum(part) - part, part)
                    own = self._order[np.repeat(left[first:last], part) + within, band]
                    likely = np.flatnonzero(mine.number_codes[own] == others.number_codes[other])
                    likely = likely[_may_be_same(mine, own[likely], others, other[likely])]
                    for start in range(0, len(likely), 100_000):
                        some = likely[start : start + 100_000]
                        a, b = own[some].astype(np.int64), other[some]
                        share = (mine.sketches[a] == others.sketches[b]).mean(axis=1)
                        good = share >= threshold
                        found.append(np.unique(a[good] * len(others) + b[good]))
                first = last
        if not found:
            return
        pairs = np.unique(np.concatenate(found))
        for start in range(0, len(pairs), 100_000):
            a, b = np.divmod(pairs[start : start + 100_000], len(others))
            shares = (mine.sketches[a] == others.sketches[b]).mean(axis=1).tolist()
            for i, j, share in zip(a.tolist(), b.tolist(), shares, strict=True):
                if same_question(mine.words[i], others.words[j]):
                    yield i, j, share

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


class Finder:
    """Holds one set of sketches in memory and finds the near copies of others."""

    def __init__(self, sketches: Sketches) -> None:
        self._sketches = sketches
        bands = np.ascontiguousarray(sketches).view(np.uint64).reshape(len(sketches), BANDS)
        self._order = np.argsort(bands, axis=0, kind="stable")
        self._sorted = np.take_along_axis(bands, self._order, axis=0)

    def near(
        self, others: Sketches, threshold: float = NEAR_COPY, *, most: int = 1_000_000
    ) -> Iterator[tuple[int, int, float]]:
        """Yield `(own index, other index, estimated similarity)`. `others` is a batch.

        `most` limits how many pairs of one band are looked at, for data where almost
        everything is alike.
        """
        if not len(self._sketches) or not len(others):
            return
        bands = np.ascontiguousarray(others).view(np.uint64).reshape(len(others), BANDS)
        seen: list[NDArray[np.int64]] = []
        for band in range(BANDS):
            column = self._sorted[:, band]
            left = np.searchsorted(column, bands[:, band], side="left")
            counts = np.searchsorted(column, bands[:, band], side="right") - left
            total = int(counts.sum())
            if not total:
                continue
            other = np.repeat(np.arange(len(others)), counts)
            within = np.arange(total) - np.repeat(np.cumsum(counts) - counts, counts)
            own = self._order[np.repeat(left, counts) + within, band]
            seen.append((own.astype(np.int64) * len(others) + other)[:most])
        if not seen:
            return
        pairs = np.unique(np.concatenate(seen))
        for start in range(0, len(pairs), 100_000):
            part = pairs[start : start + 100_000]
            own, other = np.divmod(part, len(others))
            same = (self._sketches[own] == others[other]).mean(axis=1)
            for index in np.flatnonzero(same >= threshold):
                yield int(own[index]), int(other[index]), float(same[index])

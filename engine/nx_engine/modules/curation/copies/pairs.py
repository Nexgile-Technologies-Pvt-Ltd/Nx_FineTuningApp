"""Finds which documents to compare, without comparing each with each."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence

import numpy as np
import numpy.typing as npt

from .fingerprint import PLACES, Hashes

type Places = npt.NDArray[np.int64]

#: The lowest limit that a user can set for near copies. At this likeness the bands below
#: still find 98.8% of all pairs, and from 0.7 on more than 99.9%.
LOWEST_NEAR = 0.6
#: The lowest limit for the same meaning.
LOWEST_MEANING = 0.7

_ROWS = 4
_BANDS = PLACES // _ROWS
#: In a group with more members, each is compared with the next ones only. Thousands of
#: letters from one template would otherwise give millions of pairs.
_COMPARE_ALL = 40
_COMPARE_NEXT = 12
#: How many texts with the same meaning are kept for each document.
_NEAREST = 10
_BLOCK = 512


def near_candidates(signatures: Hashes) -> Places:
    """Pairs of rows that share a band of their signatures. Two columns, the smaller first."""
    count = len(signatures)
    found: list[Places] = []
    for band in range(_BANDS):
        rows = signatures[:, band * _ROWS : (band + 1) * _ROWS].astype(np.uint64)
        key = rows[:, 0]
        for place in range(1, _ROWS):
            key = key * np.uint64(0x100000001B3) ^ rows[:, place]
        order = np.argsort(key, kind="stable")
        ordered = key[order]
        starts = np.flatnonzero(np.r_[True, ordered[1:] != ordered[:-1]])
        sizes = np.diff(np.r_[starts, count])
        for start, size in zip(starts[sizes > 1], sizes[sizes > 1], strict=True):
            found.append(_pairs_in(order[start : start + size]))
    if not found:
        return np.empty((0, 2), dtype=np.int64)
    pairs = np.concatenate(found)
    keys = np.unique(pairs[:, 0] * count + pairs[:, 1])
    return np.stack([keys // count, keys % count], axis=1)


def _pairs_in(members: Places) -> Places:
    size = len(members)  # already in rising order
    if size <= _COMPARE_ALL:
        first, second = np.triu_indices(size, k=1)
    else:
        first = np.repeat(np.arange(size), _COMPARE_NEXT)
        second = first + np.tile(np.arange(1, _COMPARE_NEXT + 1), size)
        inside = second < size
        first, second = first[inside], second[inside]
    return np.stack([members[first], members[second]], axis=1)


def estimates(signatures: Hashes, pairs: Places) -> npt.NDArray[np.float64]:
    """The estimated likeness of each pair."""
    parts = [
        (signatures[pairs[at : at + 8192, 0]] == signatures[pairs[at : at + 8192, 1]]).mean(axis=1)
        for at in range(0, len(pairs), 8192)
    ]
    return np.concatenate(parts) if parts else np.empty(0)


def meaning_pairs(
    vectors: npt.NDArray[np.float32],
    may_match: Callable[[int, Places], npt.NDArray[np.bool_]],
    lowest: float = LOWEST_MEANING,
) -> Iterator[tuple[int, int, float]]:
    """Pairs of rows whose vectors point almost the same way, the nearest ten for each row.

    `vectors` have length 1. `may_match(row, others)` says which others a row may match.
    Each row is compared with every other one, so nothing is missed. 50,000 rows with 1,024
    numbers take well under a minute on four cores.
    """
    count = len(vectors)
    for first in range(0, count, _BLOCK):
        block = vectors[first : first + _BLOCK]
        likes = block @ vectors[first:].T
        for offset, row in enumerate(likes):
            here = first + offset
            row[: offset + 1] = 0.0  # itself, and pairs that were seen from the other side
            others = np.flatnonzero(row >= lowest)
            others = others[may_match(here, others + first)]
            if len(others) > _NEAREST:
                others = others[np.argsort(-row[others], kind="stable")[:_NEAREST]]
            for other in others:
                yield here, int(other) + first, float(row[other])


def unit(vectors: Sequence[Sequence[float]]) -> npt.NDArray[np.float32]:
    """Vectors with length 1."""
    matrix = np.asarray(vectors, dtype=np.float32)
    lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
    return np.asarray(matrix / np.where(lengths == 0, 1, lengths), dtype=np.float32)

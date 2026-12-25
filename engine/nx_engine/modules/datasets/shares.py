"""What a sample says about all rows: the accepted share, how sure it is, and how many are missing.

The range is the Wilson score interval at 95 %, with the usual correction for a sample that is a
large part of all rows. Links and reasons: docs/decisions/E11.7.md
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from math import ceil, sqrt

_Z = 1.959964
# A share may be this far off in each direction before the screen calls it a claim (proposed).
WIDEST = 0.10
# With fewer rows than this, one row changes the picture too much (proposed).
FEWEST = 30


@dataclass(frozen=True, slots=True, kw_only=True)
class Share:
    """The accepted rows of a sample, and what they say about all rows."""

    accepted: int
    reviewed: int
    # All rows that the sample stands for.
    rows: int
    share: float | None
    low: float | None
    high: float | None
    # How many more rows of a random sample are needed before the share says something. 0: enough.
    needed: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Counted:
    """One category: its rows, and how many of them were reviewed and accepted."""

    rows: int
    reviewed: int
    accepted: int


def interval(share: float, size: float, rows: int) -> tuple[float, float]:
    """Between which shares the true one lies, with 95 % certainty."""
    if size >= rows:
        return share, share
    n = size * (rows - 1) / (rows - size)
    middle = (share + _Z**2 / (2 * n)) / (1 + _Z**2 / n)
    half = _Z / (1 + _Z**2 / n) * sqrt(share * (1 - share) / n + _Z**2 / (4 * n**2))
    return max(0.0, middle - half), min(1.0, middle + half)


def enough(share: float, rows: int) -> int:
    """The smallest random sample that says enough about a share near this one."""
    few, many = min(FEWEST, rows), rows
    while few < many:
        size = (few + many) // 2
        low, high = interval(share, size, rows)
        if high - low <= 2 * WIDEST:
            many = size
        else:
            few = size + 1
    return few


def together(parts: Iterable[Counted]) -> Counted:
    parts = list(parts)
    return Counted(
        rows=sum(p.rows for p in parts),
        reviewed=sum(p.reviewed for p in parts),
        accepted=sum(p.accepted for p in parts),
    )


def simple(counted: Counted) -> Share:
    """For rows that all had the same chance to be in the sample."""
    return _share(counted, counted.accepted / counted.reviewed if counted.reviewed else None, 1.0)


def weighted(parts: Iterable[Counted]) -> Share:
    """For a sample with as many rows from a small category as from a large one.

    Each category counts as much as it has rows. That makes the sample a little less sure than its
    size says (Kish's design effect). A category without a reviewed row leaves the whole open.
    """
    filled = [part for part in parts if part.rows]
    total = together(filled)
    rows = total.rows
    if not all(p.reviewed for p in filled) or not filled:
        return _share(total, None, 1.0)
    share = sum(p.rows / rows * p.accepted / p.reviewed for p in filled)
    effect = total.reviewed * sum((p.rows / rows) ** 2 / p.reviewed for p in filled)
    return _share(total, share, max(1.0, effect))


def _share(counted: Counted, share: float | None, effect: float) -> Share:
    size = counted.reviewed / effect
    low = high = None
    if share is not None:
        low, high = interval(share, size, counted.rows)
    # Without a share, the widest case counts: half of the rows are accepted.
    wanted = enough(0.5 if share is None else share, counted.rows)
    return Share(
        accepted=counted.accepted,
        reviewed=counted.reviewed,
        rows=counted.rows,
        share=share,
        low=low,
        high=high,
        needed=max(0, min(ceil((wanted - size) * effect), counted.rows - counted.reviewed)),
    )

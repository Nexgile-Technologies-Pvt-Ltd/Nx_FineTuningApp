"""How much several experts agree about the same rows (DAT-14).

The measure is **Krippendorff's alpha** for answers without an order. It compares how often two
experts gave different answers with how often that would happen by chance, when each answer is
given as often as it was here:

    1    they always gave the same answer
    0    they agreed as often as people who guess
    < 0  they agreed less often than that

It takes any number of experts, and not every expert has to judge every row. The method and the
example in the tests are from Klaus Krippendorff, Computing Krippendorff's Alpha-Reliability:
https://www.asc.upenn.edu/sites/default/files/2021-03/Computing%20Krippendorff%27s%20Alpha-Reliability.pdf
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass

# When so many answers are the same one, alpha says little (proposed).
LOPSIDED = 0.9


@dataclass(frozen=True, slots=True, kw_only=True)
class Agreement:
    # Rows with at least two answers. The others say nothing about agreement.
    rows: int = 0
    answers: int = 0
    # Rows about which everybody said the same.
    same: int = 0
    # None without a row, and when nobody ever gave another answer: then there is nothing to
    # compare the agreement with.
    alpha: float | None = None
    # How often the most frequent answer was given, from 0 to 1.
    most: float = 0.0

    @property
    def lopsided(self) -> bool:
        """Nearly all answers are the same one. One or two different opinions then change alpha
        a lot, and that nearly all rows have the same answer is no proof of agreement either."""
        return self.rows > 0 and self.most >= LOPSIDED

    @property
    def unanimous(self) -> bool:
        return self.rows > 0 and self.same == self.rows


def agreement(rows: Iterable[Sequence[Hashable]]) -> Agreement:
    """`rows` has the answers about each row, in any order."""
    paired = [answers for answers in rows if len(answers) > 1]
    if not paired:
        return Agreement()
    totals: Counter[Hashable] = Counter()
    apart = 0.0
    for answers in paired:
        counts = Counter(answers)
        totals.update(counts)
        n = len(answers)
        # Pairs of different answers. Each row counts as much as it has answers.
        apart += (n * n - sum(c * c for c in counts.values())) / (n - 1)
    n = sum(totals.values())
    by_chance = (n * n - sum(c * c for c in totals.values())) / (n - 1)
    return Agreement(
        rows=len(paired),
        answers=n,
        same=sum(len(set(answers)) == 1 for answers in paired),
        alpha=None if by_chance == 0 else 1 - apart / by_chance,
        most=max(totals.values()) / n,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Unclear:
    """A point of the rubric that experts saw differently in the same row."""

    # Counted from 1
    point: int
    # Rows in which some experts said that this point is not met, and others did not.
    split: int
    # Rows in which at least one expert said it.
    named: int
    # Some of the rows, to look at.
    rows: tuple[str, ...]


def unclear_points(
    rows: Mapping[str, Sequence[Collection[int]]], examples: int = 5
) -> tuple[Unclear, ...]:
    """Points that need better words, the worst first.

    `rows` has, for the ID of each row, the points that each expert found not met.
    """
    named: Counter[int] = Counter()
    split: defaultdict[int, list[str]] = defaultdict(list)
    for row_id, said in rows.items():
        counts = Counter(point for points in said for point in set(points))
        named.update(counts.keys())
        for point, count in counts.items():
            if count < len(said):
                split[point].append(row_id)
    return tuple(
        Unclear(point=p, split=len(ids), named=named[p], rows=tuple(ids[:examples]))
        for p, ids in sorted(split.items(), key=lambda it: (-len(it[1]), it[0]))
    )

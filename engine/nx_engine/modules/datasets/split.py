"""Divide rows into training, validation and test (DAT-8).

A single row is never placed on its own. Rows that belong together form a group, and the
whole group goes to one side. Rows belong together when

* they cite the same document,
* their documents are copies of each other,
* their questions are the same or nearly the same.

Made-up rows are not test data, so a group that has one does not go to the test side.

This file holds the rules and knows no database.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from nx_engine.contracts.datasets import DatasetsError, Split

# When groups with rows on several sides become one, the test side wins. A row may leave the
# training data, but a test row must not enter it.
_ORDER = (Split.TEST, Split.VALIDATION, Split.TRAIN)


@dataclass(frozen=True, slots=True)
class Shares:
    """Shares in percent. 80, 10 and 10 are our starting values (proposed)."""

    train: int = 80
    validation: int = 10
    test: int = 10

    def __post_init__(self) -> None:
        if min(self.train, self.validation, self.test) < 0 or self.total != 100:
            raise DatasetsError(
                f"The three shares add up to {self.total}%, and they have to add up to 100%.",
                next_step="Change one of them. A share can be 0, but not less.",
            )
        if self.train == 0:
            raise DatasetsError(
                "The training share is 0%, so there would be nothing to learn from.",
                next_step="Give the training side the largest share, for example 80%.",
            )

    @property
    def total(self) -> int:
        return self.train + self.validation + self.test

    def of(self, side: Split) -> int:
        return {
            Split.TRAIN: self.train,
            Split.VALIDATION: self.validation,
            Split.TEST: self.test,
        }[side]


@dataclass(frozen=True, slots=True)
class Item:
    """One row, as far as the split needs to know it."""

    key: int
    # Everything this row belongs to: documents, clusters and copies.
    ties: tuple[Hashable, ...]
    category: str | None = None
    # The side it already has and should keep. None for a row that was never placed.
    side: Split | None = None
    # A made-up row, unless the user allows such rows in the test data.
    made_up: bool = False


@dataclass(frozen=True, slots=True)
class Group:
    name: str
    keys: tuple[int, ...]
    ties: tuple[Hashable, ...]
    categories: Mapping[str | None, int]
    side: Split | None
    # One of its rows is made up, so the group cannot go to the test side.
    not_test: bool = False

    @property
    def size(self) -> int:
        return len(self.keys)


@dataclass(frozen=True, slots=True)
class Plan:
    sides: Mapping[int, Split]
    groups: tuple[Group, ...]
    rows: Mapping[Split, int]
    # Categories that have training rows and no test row.
    without_test: tuple[str, ...]
    # The group that alone fills the training side or more, with its share of all rows.
    too_large: tuple[Group, float] | None
    # True when there are fewer groups than sides.
    too_few: bool
    # True when no group can be the test data, because each one has made-up rows.
    only_made_up: bool = False


class _Union:
    """Joins everything that is tied together."""

    def __init__(self) -> None:
        self._parent: dict[Hashable, Hashable] = {}

    def find(self, item: Hashable) -> Hashable:
        parent = self._parent.setdefault(item, item)
        while parent != item:
            above = self._parent[parent]
            self._parent[item] = above
            item, parent = parent, above
        return item

    def join(self, first: Hashable, second: Hashable) -> None:
        a, b = self.find(first), self.find(second)
        if a != b:
            self._parent[b] = a


def group(
    items: Iterable[Item],
    tied: Iterable[tuple[Hashable, Hashable]] = (),
    alike: Iterable[tuple[int, int]] = (),
) -> list[Group]:
    """Put rows that belong together into groups.

    `tied` joins two ties, such as documents that are copies. `alike` joins two rows by key.
    """
    union = _Union()
    rows: list[Item] = []
    for item in items:
        rows.append(item)
        for tie in item.ties:
            union.join(("row", item.key), ("tie", tie))
    for first, second in tied:
        union.join(("tie", first), ("tie", second))
    for one, other in alike:
        union.join(("row", one), ("row", other))
    members: dict[Hashable, list[Item]] = {}
    for item in rows:
        members.setdefault(union.find(("row", item.key)), []).append(item)
    out = []
    for found in members.values():
        ties = tuple(dict.fromkeys(t for item in found for t in item.ties))
        sides = {item.side for item in found}
        # The name decides the place in the random order. Documents are the same in every
        # version, so the order is too. Row numbers are only used when there is no document.
        name = min(map(repr, ties), default=f"row {found[0].key}")
        out.append(
            Group(
                name=name,
                keys=tuple(item.key for item in found),
                ties=ties,
                categories=Counter(item.category for item in found),
                side=next((s for s in _ORDER if s in sides), None),
                not_test=any(item.made_up for item in found),
            )
        )
    return out


def _shuffled(groups: Sequence[Group], seed: int) -> list[Group]:
    return sorted(
        groups,
        key=lambda g: (hashlib.sha256(f"{seed}\n{g.name}".encode()).digest(), g.keys),
    )


def plan(groups: Sequence[Group], shares: Shares, seed: int) -> Plan:
    """Give each group a side. The same groups, shares and seed give the same result."""
    total = sum(g.size for g in groups)
    wanted = {side: total * shares.of(side) / 100 for side in Split}
    used = [side for side in Split if shares.of(side)]
    placed: dict[int, Split] = {}
    rows = dict.fromkeys(Split, 0)
    side_of: dict[int, Split] = {}

    def place(index: int, side: Split) -> None:
        before = placed.get(index)
        if before is not None:
            rows[before] -= groups[index].size
        placed[index] = side
        rows[side] += groups[index].size

    index_of = {id(g): i for i, g in enumerate(groups)}
    order = [index_of[id(g)] for g in _shuffled(groups, seed)]
    for index in order:
        side = groups[index].side
        if side is not None:
            place(index, side)
    for index in order:
        if index in placed:
            continue
        size = groups[index].size
        # A side takes a group when that brings it nearer to its share than leaving it out.
        open_sides = [
            s
            for s in used
            if wanted[s] - rows[s] >= size / 2 and not (s is Split.TEST and groups[index].not_test)
        ]
        if open_sides:
            place(index, max(open_sides, key=lambda s: (wanted[s] - rows[s]) / wanted[s]))
        else:
            place(index, Split.TRAIN)

    if shares.test:
        _cover_categories(groups, order, placed, place)
    for index, side in placed.items():
        for key in groups[index].keys:
            side_of[key] = side

    by_side = {
        side: {c for i, s in placed.items() if s is side for c in groups[i].categories}
        for side in Split
    }
    missing = {c for c in by_side[Split.TRAIN] - by_side[Split.TEST] if c is not None}
    largest = max(groups, key=lambda g: g.size, default=None)
    too_large = None
    if largest is not None and len(used) > 1 and largest.size >= wanted[Split.TRAIN]:
        too_large = (largest, largest.size / total)
    return Plan(
        sides=side_of,
        groups=tuple(groups),
        rows=rows,
        without_test=tuple(sorted(missing)) if shares.test else (),
        too_large=too_large,
        too_few=len(groups) < len(used),
        only_made_up=bool(shares.test and groups)
        and all(g.not_test and g.side is not Split.TEST for g in groups),
    )


def _cover_categories(
    groups: Sequence[Group],
    order: Sequence[int],
    placed: Mapping[int, Split],
    place: Callable[[int, Split], None],
) -> None:
    """Move one small group to the test side for each category that has none there."""
    covered = {c for i, s in placed.items() if s is Split.TEST for c in groups[i].categories}
    in_category: dict[str, list[int]] = {}
    for index in order:
        if placed[index] is Split.TRAIN:
            for category in groups[index].categories:
                if category is not None and category not in covered:
                    in_category.setdefault(category, []).append(index)
    for category in sorted(in_category):
        # One group has to stay, or the category would only be tested and never trained.
        free = [i for i in in_category[category] if placed[i] is Split.TRAIN]
        movable = [i for i in free if groups[i].side is None and not groups[i].not_test]
        if category in covered or len(free) < 2 or not movable:
            continue
        index = min(movable, key=lambda i: groups[i].size)
        place(index, Split.TEST)
        covered.update(c for c in groups[index].categories if c is not None)

"""Puts pairs together to groups, and suggests which document stays."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

#: In larger groups only the pairs that were compared count for the weakest link.
ALL_PAIRS_UP_TO = 40

_COPY = re.compile(
    r"\b(copy|copies|kopie|copie|copia|cópia|duplicate|duplikat|backup)\b|\(\d{1,2}\)", re.I
)
_EARLIEST = datetime.min.replace(tzinfo=UTC)


class KeepReason(StrEnum):
    BY_HAND = "by_hand"
    HAS_CATEGORY = "has_category"
    NAME_SAYS_COPY = "name_says_copy"
    NEWEST = "newest"
    LONGEST = "longest"
    FIRST = "first"


@dataclass(frozen=True, slots=True)
class Pair:
    one: str
    two: str
    same_text: bool
    #: Share of common word groups.
    overlap: float | None
    #: Likeness of the meaning.
    meaning: float | None


@dataclass(frozen=True, slots=True)
class Candidate:
    """What decides whether a document is the one to keep."""

    document_id: str
    path: str
    name: str
    word_count: int
    modified_at: datetime | None
    has_category: bool
    kept_by_hand: bool


def is_link(pair: Pair, near: float, meaning: float | None) -> bool:
    """Whether a pair counts at these limits. Without a limit, the meaning does not count."""
    if pair.same_text:
        return True
    if pair.overlap is not None and pair.overlap >= near:
        return True
    return meaning is not None and pair.meaning is not None and pair.meaning >= meaning


def groups(links: Iterable[Pair]) -> list[list[str]]:
    """Documents that hang together, each group in rising order."""
    above: dict[str, str] = {}

    def top(item: str) -> str:
        above.setdefault(item, item)
        while above[item] != item:
            above[item] = above[above[item]]
            item = above[item]
        return item

    for link in links:
        one, two = top(link.one), top(link.two)
        if one != two:
            above[max(one, two)] = min(one, two)
    found: defaultdict[str, list[str]] = defaultdict(list)
    for item in above:
        found[top(item)].append(item)
    return sorted(sorted(members) for members in found.values())


def choose_keeper(candidates: Sequence[Candidate]) -> tuple[str, KeepReason]:
    """The document to keep, and what made the difference to the next best one."""
    rules: list[tuple[KeepReason, Callable[[Candidate], Any]]] = [
        (KeepReason.BY_HAND, lambda c: not c.kept_by_hand),
        (KeepReason.HAS_CATEGORY, lambda c: not c.has_category),
        (KeepReason.NAME_SAYS_COPY, lambda c: _COPY.search(c.name) is not None),
        (KeepReason.NEWEST, lambda c: -_seconds(c.modified_at)),
        (KeepReason.LONGEST, lambda c: -c.word_count),
        (KeepReason.FIRST, lambda c: (len(c.path), c.path, c.document_id)),
    ]
    ordered = sorted(candidates, key=lambda c: tuple(rule(c) for _, rule in rules))
    best = ordered[0]
    if len(ordered) > 1:
        for reason, rule in rules:
            if rule(best) != rule(ordered[1]):
                return best.document_id, reason
    return best.document_id, KeepReason.FIRST


def _seconds(moment: datetime | None) -> float:
    return 0.0 if moment is None or moment <= _EARLIEST else moment.timestamp()


def old_names(new: Sequence[Sequence[str]], before: Mapping[str, str]) -> dict[int, str]:
    """Which new group continues which old one, so that a group keeps its number.

    `before` maps documents to their old group. The largest overlap wins, and each old
    group goes on in one new group only.
    """
    shared: defaultdict[tuple[int, str], int] = defaultdict(int)
    for place, members in enumerate(new):
        for member in members:
            if member in before:
                shared[place, before[member]] += 1
    chosen: dict[int, str] = {}
    taken: set[str] = set()
    for (place, old), _ in sorted(shared.items(), key=lambda item: (-item[1], item[0])):
        if place not in chosen and old not in taken:
            chosen[place] = old
            taken.add(old)
    return chosen

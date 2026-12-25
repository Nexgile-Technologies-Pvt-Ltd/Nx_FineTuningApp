"""Finds links that go round in a circle, such as A is part of B, and B is part of A."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .terms import ORDERED, LinkKind

MOST_STARTS = 50


@dataclass(frozen=True, slots=True)
class Link:
    id: str
    source: str
    kind: LinkKind
    target: str


def find_loops(links: Iterable[Link]) -> list[tuple[Link, ...]]:
    """One circle for each group of terms that go round, as short as possible. Each kind of link counts alone."""
    of_kind: defaultdict[LinkKind, list[Link]] = defaultdict(list)
    for link in links:
        if link.kind in ORDERED:
            of_kind[link.kind].append(link)
    found = []
    for kind in ORDERED:
        ways: defaultdict[str, list[Link]] = defaultdict(list)
        for link in of_kind[kind]:
            ways[link.source].append(link)
        for group in _groups(ways):
            inside = {source: [it for it in ways[source] if it.target in group] for source in group}
            found.append(_shortest(inside))
    return sorted(found, key=lambda loop: loop[0].id)


def loop_with(link: Link, links: Iterable[Link]) -> tuple[Link, ...] | None:
    """The circle that this link closes together with the others."""
    if link.kind not in ORDERED:
        return None
    if link.source == link.target:
        return (link,)
    ways: defaultdict[str, list[Link]] = defaultdict(list)
    for other in links:
        if other.kind is link.kind and other.id != link.id:
            ways[other.source].append(other)
    way = _way(link.target, link.source, ways)
    return None if way is None else (link, *way)


def _groups(ways: Mapping[str, Sequence[Link]]) -> list[set[str]]:
    """Terms that can all reach each other (Tarjan's algorithm, without recursion)."""
    number: dict[str, int] = {}
    lowest: dict[str, int] = {}
    open_terms: list[str] = []
    is_open: set[str] = set()
    groups: list[set[str]] = []
    for start in sorted(ways):
        if start in number:
            continue
        work = [(start, iter(ways.get(start, ())))]
        number[start] = lowest[start] = len(number)
        open_terms.append(start)
        is_open.add(start)
        while work:
            term, rest = work[-1]
            link = next(rest, None)
            if link is not None:
                other = link.target
                if other not in number:
                    number[other] = lowest[other] = len(number)
                    open_terms.append(other)
                    is_open.add(other)
                    work.append((other, iter(ways.get(other, ()))))
                elif other in is_open:
                    lowest[term] = min(lowest[term], number[other])
                continue
            work.pop()
            if work:
                before = work[-1][0]
                lowest[before] = min(lowest[before], lowest[term])
            if lowest[term] == number[term]:
                group: set[str] = set()
                while not group or term not in group:
                    group.add(last := open_terms.pop())
                    is_open.discard(last)
                if len(group) > 1 or any(it.target == term for it in ways.get(term, ())):
                    groups.append(group)
    return groups


def _shortest(ways: Mapping[str, Sequence[Link]]) -> tuple[Link, ...]:
    best: tuple[Link, ...] | None = None
    # In a large group, a way round that is short enough to read is found from any of the first terms.
    for start in sorted(ways)[:MOST_STARTS]:
        for link in ways[start]:
            way = () if link.target == start else _way(link.target, start, ways)
            if way is not None and (best is None or len(way) + 1 < len(best)):
                best = (link, *way)
        if best is not None and len(best) <= 2:
            break
    assert best is not None  # each group goes round
    return best


def _way(start: str, end: str, ways: Mapping[str, Sequence[Link]]) -> tuple[Link, ...] | None:
    """The shortest way from one term to another."""
    came: dict[str, Link | None] = {start: None}
    now = [start]
    while now:
        following = []
        for term in now:
            for link in ways.get(term, ()):
                if link.target in came:
                    continue
                came[link.target] = link
                if link.target == end:
                    way = []
                    at: Link | None = link
                    while at is not None:
                        way.append(at)
                        at = came[at.source]
                    return tuple(reversed(way))
                following.append(link.target)
        now = following
    return None

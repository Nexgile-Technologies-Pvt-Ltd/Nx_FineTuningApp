"""Compares a draft with the small known map in `fixtures/curation/concept_map`."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nx_engine.modules.curation.concepts.terms import LinkKind, fold

FOLDER = Path(__file__).parents[5] / "fixtures" / "curation" / "concept_map"

type Words = tuple[str, ...]


def passages() -> list[dict[str, str]]:
    lines = (FOLDER / "passages.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def known_map() -> dict[str, Any]:
    known: dict[str, Any] = json.loads((FOLDER / "map.json").read_text(encoding="utf-8"))
    return known


@dataclass(frozen=True, slots=True)
class Score:
    right: int
    drafted: int
    known: int
    wrong: tuple[str, ...]
    missed: tuple[str, ...]

    def __str__(self) -> str:
        precision = self.right / self.drafted if self.drafted else 0.0
        recall = self.right / self.known if self.known else 0.0
        return (
            f"precision {self.right}/{self.drafted} = {precision:.2f}, "
            f"recall {self.right}/{self.known} = {recall:.2f}"
        )


def _said(key: Any) -> str:
    """A term, a pair of names or a link as text."""
    if isinstance(key, str):
        return key
    if all(isinstance(it, str) and not isinstance(it, LinkKind) for it in key):
        return " ".join(key)
    return " / ".join(map(_said, sorted(key, key=str) if isinstance(key, frozenset) else key))


def _score[Key](drafted: Iterable[Key], known: Iterable[Key], skip: Iterable[Key] = ()) -> Score:
    wanted, made = set(known), set(drafted) - set(skip)
    return Score(
        len(made & wanted),
        len(made),
        len(wanted),
        tuple(sorted(map(_said, made - wanted))),
        tuple(sorted(map(_said, wanted - made))),
    )


type NamedLink = tuple[str, str, str]
"""A term, a kind of link, and another term."""


def score(
    terms: Sequence[str],
    other_names: Sequence[tuple[str, str]],
    links: Sequence[NamedLink],
    known: Mapping[str, Any],
) -> dict[str, Score]:
    """Terms count once, whichever of their names the draft calls the main one."""
    main = {
        fold(name): fold(term)
        for term, others in known["terms"].items()
        for name in (term, *others)
    }
    may = {fold(name) for name in known["may"]}

    def term(name: str) -> Words:
        return main.get(fold(name), fold(name))

    def link(one: str, kind: str, two: str) -> tuple[Words, LinkKind, Words]:
        ends = [term(one), term(two)]
        if kind == LinkKind.RELATED:  # the same in both directions
            ends.sort()
        return ends[0], LinkKind(kind), ends[1]

    drafted = [link(*it) for it in links]
    wanted = [link(*it) for it in known["links"]]
    not_counted = [it for it in drafted if it[0] in may or it[2] in may]
    return {
        "terms": _score(map(term, terms), map(fold, known["terms"]), may),
        "other names": _score(
            (frozenset((fold(one), fold(two))) for one, two in other_names),
            (
                frozenset((fold(name), fold(other)))
                for name, others in known["terms"].items()
                for other in others
            ),
        ),
        "links with their kind": _score(drafted, wanted, not_counted),
        "links of any kind": _score(
            (frozenset((a, b)) for a, _, b in drafted),
            (frozenset((a, b)) for a, _, b in wanted),
            (frozenset((a, b)) for a, _, b in not_counted),
        ),
    }

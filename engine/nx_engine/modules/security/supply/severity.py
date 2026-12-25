"""How bad a known hole is.

GitHub's reviewed reports say it in a word. The others carry only a CVSS vector, so the score is
computed here, by the rules that FIRST publishes. The usual Python package for it is LGPL, which
AGENTS.md does not allow.

- CVSS 3.1: https://www.first.org/cvss/v3.1/specification-document, chapter 7
- CVSS 4.0: https://www.first.org/cvss/v4.0/specification-document, chapter 8, and FIRST's own
  calculator, from which the table and `_score_4` come (BSD-2-Clause, Copyright FIRST, Red Hat,
  and contributors): https://www.first.org/cvss/calculator/cvss_score.js
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from enum import IntEnum
from functools import cache
from importlib import resources
from itertools import product
from typing import Any


class Level(IntEnum):
    NONE = 0
    LOW = 1
    MODERATE = 2
    HIGH = 3
    CRITICAL = 4
    UNKNOWN = 5
    """Nobody has rated it yet. It counts like a critical one until a person has looked."""

    @property
    def word(self) -> str:
        return "not rated yet" if self is Level.UNKNOWN else self.name.lower()


def level_of(report: Mapping[str, Any]) -> Level:
    """The level of one report from OSV: https://ossf.github.io/osv-schema/"""
    places = [report, *report.get("affected", ())]
    words = [(place.get("database_specific") or {}).get("severity") for place in places]
    found = [
        Level[word.upper()] for word in words if isinstance(word, str) and word.upper() in _WORDS
    ]
    if found:
        return max(found)
    vectors = [rating for place in places for rating in place.get("severity") or ()]
    scores = [score(rating.get("score", "")) for rating in vectors]
    return max((_level(value) for value in scores if value is not None), default=Level.UNKNOWN)


_WORDS = frozenset({"LOW", "MODERATE", "HIGH", "CRITICAL"})


def _level(value: float) -> Level:
    """https://www.first.org/cvss/v4.0/specification-document, table 22. The same as in 3.1."""
    for limit, level in ((9.0, Level.CRITICAL), (7.0, Level.HIGH), (4.0, Level.MODERATE)):
        if value >= limit:
            return level
    return Level.LOW if value > 0 else Level.NONE


def score(vector: str) -> float | None:
    """The score of a vector, or None when this version of CVSS is not known here."""
    version, _, rest = vector.partition("/")
    values = dict(part.split(":", 1) for part in rest.split("/") if ":" in part)
    try:
        if version in ("CVSS:3.0", "CVSS:3.1"):
            return _score_3(values)
        if version == "CVSS:4.0":
            return _score_4(values)
    except KeyError:
        return None  # a value is missing or is not one of CVSS
    return None


_IMPACT_3 = {"H": 0.56, "L": 0.22, "N": 0.0}
_ACCESS_3 = {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}
_COMPLEXITY_3 = {"L": 0.77, "H": 0.44}
_RIGHTS_3 = {"U": {"N": 0.85, "L": 0.62, "H": 0.27}, "C": {"N": 0.85, "L": 0.68, "H": 0.5}}
_PERSON_3 = {"N": 0.85, "R": 0.62}


def _score_3(v: Mapping[str, str]) -> float:
    changed = v["S"] == "C"
    base = 1 - math.prod(1 - _IMPACT_3[v[name]] for name in ("C", "I", "A"))
    impact = 7.52 * (base - 0.029) - 3.25 * (base - 0.02) ** 15 if changed else 6.42 * base
    ease = (
        8.22
        * _ACCESS_3[v["AV"]]
        * _COMPLEXITY_3[v["AC"]]
        * _RIGHTS_3[v["S"]][v["PR"]]
        * _PERSON_3[v["UI"]]
    )
    if impact <= 0:
        return 0.0
    total = min((1.08 if changed else 1.0) * (impact + ease), 10)
    # Rounds up to one decimal, in whole numbers as appendix A of the specification asks.
    whole = round(total * 100_000)
    return whole / 100_000 if whole % 10_000 == 0 else (whole // 10_000 + 1) / 10


# CVSS 4.0. Each number is the distance of a value from the worst one, in tenths.
_STEPS = {
    "AV": {"N": 0, "A": 1, "L": 2, "P": 3},
    "PR": {"N": 0, "L": 1, "H": 2},
    "UI": {"N": 0, "P": 1, "A": 2},
    "AC": {"L": 0, "H": 1},
    "AT": {"N": 0, "P": 1},
    "VC": {"H": 0, "L": 1, "N": 2},
    "VI": {"H": 0, "L": 1, "N": 2},
    "VA": {"H": 0, "L": 1, "N": 2},
    "SC": {"H": 1, "L": 2, "N": 3},
    "SI": {"S": 0, "H": 1, "L": 2, "N": 3},
    "SA": {"S": 0, "H": 1, "L": 2, "N": 3},
    "CR": {"H": 0, "M": 1, "L": 2},
    "IR": {"H": 0, "M": 1, "L": 2},
    "AR": {"H": 0, "M": 1, "L": 2},
}
_GROUPS = (
    ("AV", "PR", "UI"),
    ("AC", "AT"),
    ("VC", "VI", "VA", "CR", "IR", "AR"),
    ("SC", "SI", "SA"),
)
_WORST: tuple[Mapping[Any, tuple[str, ...]], ...] = (
    {
        0: ("AV:N/PR:N/UI:N",),
        1: ("AV:A/PR:N/UI:N", "AV:N/PR:L/UI:N", "AV:N/PR:N/UI:P"),
        2: ("AV:P/PR:N/UI:N", "AV:A/PR:L/UI:P"),
    },
    {0: ("AC:L/AT:N",), 1: ("AC:H/AT:N", "AC:L/AT:P")},
    {
        (0, 0): ("VC:H/VI:H/VA:H/CR:H/IR:H/AR:H",),
        (0, 1): ("VC:H/VI:H/VA:L/CR:M/IR:M/AR:H", "VC:H/VI:H/VA:H/CR:M/IR:M/AR:M"),
        (1, 0): ("VC:L/VI:H/VA:H/CR:H/IR:H/AR:H", "VC:H/VI:L/VA:H/CR:H/IR:H/AR:H"),
        (1, 1): (
            "VC:L/VI:H/VA:L/CR:H/IR:M/AR:H",
            "VC:L/VI:H/VA:H/CR:H/IR:M/AR:M",
            "VC:H/VI:L/VA:H/CR:M/IR:H/AR:M",
            "VC:H/VI:L/VA:L/CR:M/IR:H/AR:H",
            "VC:L/VI:L/VA:H/CR:H/IR:H/AR:M",
        ),
        (2, 1): ("VC:L/VI:L/VA:L/CR:H/IR:H/AR:H",),
    },
    {0: ("SC:H/SI:S/SA:S",), 1: ("SC:H/SI:H/SA:H",), 2: ("SC:L/SI:L/SA:L",)},
)
_DEPTH: tuple[Mapping[Any, int], ...] = (
    {0: 1, 1: 4, 2: 5},
    {0: 1, 1: 2},
    {(0, 0): 7, (0, 1): 6, (1, 0): 8, (1, 1): 8, (2, 1): 10},
    {0: 6, 1: 5, 2: 4},
)


@cache
def _table() -> Mapping[str, float]:
    file = resources.files(__package__).joinpath("data", "cvss4.json")
    scores: dict[str, float] = json.loads(file.read_text("utf-8"))["scores"]
    return scores


def _score_4(given: Mapping[str, str]) -> float:
    v = _effective(given)
    if all(v[name] == "N" for name in ("VC", "VI", "VA", "SC", "SI", "SA")):
        return 0.0
    e1, e2, e3, e4, e5, e6 = group = _groups(v)
    table = _table()
    value = table["".join(map(str, group))]

    def lower(*other: int) -> float | None:
        return table.get("".join(map(str, other)))

    if (e3, e6) == (0, 0):
        both = (lower(e1, e2, 0, e4, e5, 1), lower(e1, e2, 1, e4, e5, 0))
        next_impact = max((it for it in both if it is not None), default=None)
    elif (e3, e6) == (1, 0):
        next_impact = lower(e1, e2, 1, e4, e5, 1)
    else:
        next_impact = lower(e1, e2, e3 + 1, e4, e5, e6)
    below = (
        lower(e1 + 1, *group[1:]),
        lower(e1, e2 + 1, *group[2:]),
        next_impact,
        lower(e1, e2, e3, e4 + 1, e5, e6),
    )

    keys: tuple[Any, ...] = (e1, e2, (e3, e6), e4)
    distances = _distances(v, [worst[key] for worst, key in zip(_WORST, keys, strict=True)])
    parts = [
        (value - next_value) * distance / depth[key]
        for next_value, distance, depth, key in zip(below, distances, _DEPTH, keys, strict=True)
        if next_value is not None
    ]
    # The fifth group (E) has no steps inside, so it only counts in the mean.
    count = len(parts) + (lower(e1, e2, e3, e4, e5 + 1, e6) is not None)
    value -= sum(parts) / count if count else 0
    # Exact halves go up. FIRST's calculator goes either way there, because of tiny errors in its
    # sums, so 1 vector in about 200 gets 0.1 more here.
    return math.floor(min(max(value, 0.0), 10.0) * 10 + 0.5 + 1e-6) / 10


def _effective(given: Mapping[str, str]) -> dict[str, str]:
    """What nobody stated counts as the worst case, and a modified value replaces the first one."""
    v = {name: given[name] for name in _STEPS if name not in ("CR", "IR", "AR")}
    v |= {name: "H" if given.get(name, "X") == "X" else given[name] for name in ("CR", "IR", "AR")}
    v |= {name: given[f"M{name}"] for name in v if given.get(f"M{name}", "X") != "X"}
    v["E"] = "A" if given.get("E", "X") == "X" else given["E"]
    return v


def _groups(v: Mapping[str, str]) -> tuple[int, int, int, int, int, int]:
    first = [v["AV"] == "N", v["PR"] == "N", v["UI"] == "N"]
    e1 = 0 if all(first) else 1 if any(first) and v["AV"] != "P" else 2
    e2 = 0 if v["AC"] == "L" and v["AT"] == "N" else 1
    high = [v[name] == "H" for name in ("VC", "VI", "VA")]
    e3 = 0 if high[0] and high[1] else 1 if any(high) else 2
    e4 = 0 if "S" in (v["SI"], v["SA"]) else 1 if "H" in (v["SC"], v["SI"], v["SA"]) else 2
    needs = [v[name] == "H" for name in ("CR", "IR", "AR")]
    e6 = 0 if any(a and b for a, b in zip(high, needs, strict=True)) else 1
    return e1, e2, e3, e4, {"A": 0, "P": 1, "U": 2}[v["E"]], e6


def _distances(v: Mapping[str, str], worst: list[tuple[str, ...]]) -> list[int]:
    """How far the vector is from the worst one of its groups that is at least as bad."""
    for combination in product(*worst):
        parts = (part.split(":") for vector in combination for part in vector.split("/"))
        top = {name: value for name, value in parts}
        steps = {name: _STEPS[name][v[name]] - _STEPS[name][top[name]] for name in _STEPS}
        if min(steps.values()) >= 0:
            break
    return [sum(steps[name] for name in names) for names in _GROUPS]

"""Compare the tested options. Plain logic, without any storage and without any model (FIT-8)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from nx_engine.contracts.pricing import Money


class FitOptionKind(StrEnum):
    """The cheaper options, from the least work to the most."""

    CURRENT_PROMPT = "current_prompt"
    IMPROVED_PROMPT = "improved_prompt"
    SMALL_MODEL = "small_model"
    RETRIEVAL = "retrieval"


_ORDER = {kind: number for number, kind in enumerate(FitOptionKind)}


@dataclass(frozen=True, slots=True, kw_only=True)
class Measured:
    """The result of one option on the test set."""

    key: str
    kind: FitOptionKind
    label: str
    cases: int
    passed: int
    errors: int
    """Cases without an answer. They are in ``cases`` and count as wrong."""
    rate: float | None
    low: float | None
    high: float | None
    passes: bool | None
    """Whether it meets the rules of the model line. None when these rules could not be applied."""
    cost: Money | None
    """For 1,000 cases. None means not known, and never free."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    headline: str
    detail: str
    suggested: str | None = None
    """The key of the option to go on with."""
    as_good: tuple[str, ...] = field(default=())
    """Passing options that nobody can tell apart from the best one with this many cases."""


def compare(tested: Sequence[Measured]) -> Finding:
    """The cheapest option among those that pass and are as good as the best one."""
    known = [one for one in tested if one.rate is not None]
    if not known:
        return Finding(
            headline="No option has a result yet.",
            detail="Each option needs answers for the cases of the test set.",
        )
    if all(one.passes is None for one in known):
        best = max(known, key=_score)
        return Finding(
            headline=f"{best.label} has the best result, with {_rate(best)}.",
            detail="The rules for passing are not ready for this model line, so the app cannot "
            "say whether this is good enough.",
        )
    passing = [one for one in known if one.passes]
    if not passing:
        best = max(known, key=_score)
        return Finding(
            headline="No option passes the test.",
            detail=f"The best one is {best.label}, with {_rate(best)}.",
        )
    best = max(passing, key=_score)
    as_good = [one for one in passing if one is best or _overlap(one, best)]
    currencies = {one.cost.currency for one in as_good if one.cost is not None}
    suggested = min(as_good, key=_price) if len(currencies) == 1 else best
    detail = (
        _reason(suggested, best, as_good)
        if len(currencies) < 2
        else "Other options are as good within the interval, but their costs are in different "
        "currencies, so the app does not compare them."
    )
    return Finding(
        headline=f"{suggested.label} is good enough, with {_rate(suggested)}.",
        detail=detail,
        suggested=suggested.key,
        as_good=tuple(one.key for one in as_good),
    )


def _reason(suggested: Measured, best: Measured, as_good: Sequence[Measured]) -> str:
    others = [one for one in as_good if one is not suggested]
    if not others:
        return "It is the only option that passes, or clearly the best one."
    unknown = [one.label for one in as_good if one.cost is None]
    if suggested.cost is None:
        return (
            "Other options are as good within the interval. The cost is not known, so the app "
            "cannot say which one is cheaper."
        )
    words = f"It costs {suggested.cost.show()} for 1,000 cases."
    if suggested is not best:
        words += f" {best.label} has {_rate(best)}, but the intervals overlap, and it costs more."
    elif unknown:
        words += " Other options are as good within the interval."
    else:
        words += " The other options that are as good within the interval cost more."
    if unknown:
        words += f" The cost of {', '.join(unknown)} is not known."
    return words


def _overlap(one: Measured, best: Measured) -> bool:
    if one.high is None or best.low is None:
        return one.rate == best.rate
    return one.high >= best.low


def _score(one: Measured) -> tuple[float, int]:
    return one.rate or 0.0, -_ORDER[one.kind]


def _price(one: Measured) -> tuple[bool, int, int]:
    return one.cost is None, one.cost.total_picos if one.cost else 0, _ORDER[one.kind]


def _rate(one: Measured) -> str:
    return f"{one.passed:,} of {one.cases:,} cases"

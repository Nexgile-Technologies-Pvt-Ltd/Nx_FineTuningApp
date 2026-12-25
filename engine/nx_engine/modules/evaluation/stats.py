"""How sure a pass rate is, and whether one is better than another (EVL-6).

Every method here is named in docs/decisions/E16.5.md with a link to where it is
described. The tests check the numbers against published examples and SciPy, and a
simulation checks how often the intervals hold.

Plain Python on purpose: the engine needs only a handful of quantiles, and SciPy would add
more than 100 MB to the installed app.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache

from nx_engine.contracts.evaluation import Difference, Interval, PairedComparison, Score

CONFIDENCE = 0.95

CLOPPER_PEARSON = "Clopper-Pearson (exact)"
CLOPPER_PEARSON_GROUPS = "Clopper-Pearson with the effective number of cases (Korn-Graubard)"
TANGO = "Tango score interval for paired pass rates"
T_MEAN = "t interval for a mean"
T_GROUPS = "t interval over the means of the groups"
EXACT_MCNEMAR = "exact McNemar test"


# --- Distributions --------------------------------------------------------


def beta_cdf(x: float, a: float, b: float) -> float:
    """The regularised incomplete beta function, by its continued fraction."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    if x > (a + 1) / (a + b + 2):
        return 1.0 - beta_cdf(1 - x, b, a)  # The fraction converges fast on this side only.
    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    )
    tiny = 1e-300
    c, d = 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > tiny else tiny)
    fraction = d
    for m in range(1, 10_000):
        for step in (
            m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
            -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1)),
        ):
            d = 1 + step * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + step / c
            c = c if abs(c) > tiny else tiny
            fraction *= d * c
        if abs(d * c - 1) < 1e-15:
            break
    return front * fraction / a


def _solve(function: Callable[[float], float], low: float, high: float) -> float:
    """Where a rising function crosses zero."""
    for _ in range(200):
        middle = (low + high) / 2
        if middle in (low, high):
            break
        if function(middle) < 0:
            low = middle
        else:
            high = middle
    return (low + high) / 2


@lru_cache(maxsize=4096)
def beta_quantile(p: float, a: float, b: float) -> float:
    return _solve(lambda x: beta_cdf(x, a, b) - p, 0.0, 1.0)


def normal_quantile(p: float) -> float:
    return _solve(lambda z: 0.5 * math.erfc(-z / math.sqrt(2)) - p, -40.0, 40.0)


@lru_cache(maxsize=4096)
def t_quantile(p: float, degrees: float) -> float:
    """Student's t, for `p` above one half."""
    x = beta_quantile(2 * (1 - p), degrees / 2, 0.5)
    return math.sqrt(degrees * (1 - x) / x)


# --- One pass rate --------------------------------------------------------


def pass_interval(
    passed: float, cases: float, confidence: float = CONFIDENCE
) -> tuple[float, float]:
    """The two-sided exact interval. It holds for few cases, and for 0% and 100% too."""
    alpha = 1 - confidence
    low = 0.0 if passed <= 0 else beta_quantile(alpha / 2, passed, cases - passed + 1)
    high = 1.0 if passed >= cases else beta_quantile(1 - alpha / 2, passed + 1, cases - passed)
    return low, high


def lowest_pass_rate(passed: float, cases: float, confidence: float = CONFIDENCE) -> float:
    """The one-sided limit: with this confidence the true pass rate is not lower."""
    return 0.0 if passed <= 0 else beta_quantile(1 - confidence, passed, cases - passed + 1)


def highest_failure_rate(failures: float, cases: float, confidence: float = CONFIDENCE) -> float:
    """The one-sided limit for failures: about 0.6% after 500 passes of 500."""
    return 1 - lowest_pass_rate(cases - failures, cases, confidence)


@dataclass(frozen=True, slots=True, kw_only=True)
class Effective:
    """How much a sample of related cases is worth.

    Ten questions about one document say less than ten questions about ten documents.
    """

    passed: float
    cases: float
    groups: int
    adjusted: bool


def effective(outcomes: Sequence[bool], groups: Sequence[str | None] | None) -> Effective:
    """Count related cases by group, after Korn and Graubard (1998).

    A case without a group is a group of its own.
    """
    cases, passed = len(outcomes), sum(outcomes)
    plain = Effective(passed=passed, cases=cases, groups=cases, adjusted=False)
    if groups is None or cases == 0:
        return plain
    members: dict[str, list[bool]] = {}
    for index, (outcome, group) in enumerate(zip(outcomes, groups, strict=True)):
        members.setdefault(f"case:{index}" if group is None else f"group:{group}", []).append(
            outcome
        )
    count = len(members)
    if count == cases or passed in (0, cases) or count < 2:
        # With only passes or only failures the data cannot show how alike the cases are.
        return Effective(passed=passed, cases=cases, groups=count, adjusted=False)
    rate = passed / cases
    spread = sum((sum(m) - len(m) * rate) ** 2 for m in members.values())
    variance = count / (count - 1) * spread / cases**2
    if variance <= 0:
        return Effective(passed=passed, cases=cases, groups=count, adjusted=False)
    p = 1 - (1 - CONFIDENCE) / 2
    fewer = (t_quantile(p, cases - 1) / t_quantile(p, count - 1)) ** 2
    worth = min(cases, rate * (1 - rate) / variance * fewer)
    return Effective(passed=rate * worth, cases=worth, groups=count, adjusted=worth < cases)


def lower_limit(outcomes: Sequence[bool], groups: Sequence[str | None] | None = None) -> float:
    """The one-sided lower limit for the pass rate, with related cases counted by group."""
    worth = effective(outcomes, groups)
    return lowest_pass_rate(worth.passed, worth.cases) if worth.cases else 0.0


def score(
    outcomes: Sequence[bool],
    *,
    errors: int = 0,
    groups: Sequence[str | None] | None = None,
    warnings: Sequence[str] = (),
) -> Score:
    """`errors` of the outcomes that are False were errors, not wrong answers."""
    cases, passed = len(outcomes), sum(outcomes)
    notes = list(warnings)
    if cases == 0:
        return Score(
            cases=0, passed=0, failed=0, errors=0, rate=None, interval=None, warnings=tuple(notes)
        )
    worth = effective(outcomes, groups)
    low, high = pass_interval(worth.passed, worth.cases)
    limit = 1 - lowest_pass_rate(worth.passed, worth.cases)
    if worth.groups < cases:
        notes.append(_group_note(worth, cases, passed))
    if errors:
        word = "case" if errors == 1 else "cases"
        notes.append(f"{errors} {word} ended without a grade. They count as not passed.")
    return Score(
        cases=cases,
        passed=passed,
        failed=cases - passed - errors,
        errors=errors,
        rate=passed / cases,
        interval=Interval(
            low=low,
            high=high,
            confidence=CONFIDENCE,
            method=CLOPPER_PEARSON_GROUPS if worth.adjusted else CLOPPER_PEARSON,
        ),
        failure_limit=limit,
        warnings=tuple(notes),
    )


def _group_note(worth: Effective, cases: int, passed: int) -> str:
    groups = "one group" if worth.groups == 1 else f"{worth.groups} groups"
    text = f"The {cases} cases belong to {groups}, such as one document or conversation."
    if worth.adjusted:
        return f"{text} Related cases say less, so they count like {worth.cases:.0f} cases."
    if passed == cases:
        limit = highest_failure_rate(0, worth.groups)
        return (
            f"{text} If the cases of a group always pass or fail together, the true failure "
            f"rate could be up to {limit:.1%}."
        )
    return text


# --- Two pass rates on the same cases -------------------------------------


def _tango(difference: float, fixed: int, broken: int, pairs: int) -> float:
    """Tango's score statistic for a true difference of `difference` (his formula 9)."""
    a = 2 * pairs
    b = -fixed - broken + (2 * pairs - fixed + broken) * difference
    c = -broken * difference * (1 - difference)
    share = (math.sqrt(max(0.0, b * b - 4 * a * c)) - b) / (2 * a)
    variance = pairs * (2 * share + difference * (1 - difference))
    distance = fixed - broken - pairs * difference
    if variance <= 1e-15:
        return 0.0 if abs(distance) < 1e-12 else math.copysign(math.inf, distance)
    return distance / math.sqrt(variance)


def paired_interval(
    fixed: int, broken: int, pairs: int, confidence: float = CONFIDENCE
) -> tuple[float, float]:
    """The interval for "subject's rate minus reference's rate"."""
    z = normal_quantile(1 - (1 - confidence) / 2)
    now = (fixed - broken) / pairs
    low = _solve(lambda d: z - _tango(d, fixed, broken, pairs), -1.0, now)
    high = _solve(lambda d: -z - _tango(d, fixed, broken, pairs), now, 1.0)
    return max(-1.0, low), min(1.0, high)


def mcnemar(fixed: int, broken: int) -> float:
    """The exact two-sided p-value: how often chance alone gives a split like this one."""
    changed = fixed + broken
    if changed == 0:
        return 1.0
    fewer = min(fixed, broken)
    tail = sum(math.comb(changed, k) for k in range(fewer + 1))
    return min(1.0, float(2 * tail / 2**changed))


RESOLUTION = 0.10
""""No clear difference" is only said when the true difference is most likely smaller than
this (proposed). Otherwise the sample is too small to say even that."""


def not_comparable(who: str, reason: str) -> PairedComparison:
    return PairedComparison(
        difference=Difference.NOT_COMPARABLE,
        cases=0,
        fixed=0,
        broken=0,
        both_passed=0,
        both_failed=0,
        change=None,
        interval=None,
        detail=f"There is no comparison with {who}, because {reason}.",
    )


def chance_of_more(times: int, tries: int, others: int, other_tries: int) -> float:
    """How often chance alone puts at least so many of all hits into this group.

    Fisher's exact test with one side: `times` of `tries` here, `others` of `other_tries` in
    the group to compare with, and no difference between the two.
    """
    hits, everything = times + others, tries + other_tries
    ways = sum(
        math.comb(tries, here) * math.comb(other_tries, hits - here)
        for here in range(times, min(tries, hits) + 1)
    )
    return ways / math.comb(everything, hits)


def compare(
    subject: Mapping[str, bool],
    reference: Mapping[str, bool],
    *,
    who: str = "the reference",
    left_out: int = 0,
    level: float = 1 - CONFIDENCE,
) -> PairedComparison:
    """Compare case by case. The keys are case IDs.

    `level` is the error level for a claim. `holm` gives a stricter one when many slices
    are compared at once. `left_out` cases had no result on the side of the reference.
    """
    if set(subject) != set(reference):
        return not_comparable(who, "the cases were not the same")
    pairs = len(subject)
    fixed = sum(subject[key] and not reference[key] for key in subject)
    broken = sum(reference[key] and not subject[key] for key in subject)
    both = sum(subject[key] and reference[key] for key in subject)
    if pairs == 0:
        return PairedComparison(
            difference=Difference.NOT_ENOUGH_CASES,
            cases=0,
            fixed=0,
            broken=0,
            both_passed=0,
            both_failed=0,
            change=None,
            interval=None,
            detail=f"There is no case to compare with {who}.",
        )
    low, high = paired_interval(fixed, broken, pairs)
    chance = mcnemar(fixed, broken)
    if chance < level:
        difference = Difference.BETTER if fixed > broken else Difference.WORSE
    elif low < -RESOLUTION or high > RESOLUTION:
        difference = Difference.NOT_ENOUGH_CASES
    else:
        difference = Difference.NO_CLEAR_DIFFERENCE
    words = {
        Difference.BETTER: f"Better than {who}",
        Difference.WORSE: f"Worse than {who}",
        Difference.NO_CLEAR_DIFFERENCE: f"No clear difference to {who}",
        Difference.NOT_ENOUGH_CASES: f"Not enough cases to compare with {who}",
    }[difference]
    detail = (
        f"{words}: {fixed} of {pairs} cases got better and {broken} got worse. The true "
        f"difference lies between {_points(low)} and {_points(high)} points."
    )
    if left_out:
        have = "case has" if left_out == 1 else "cases have"
        detail += (
            f" {left_out} {have} no result there and {'is' if left_out == 1 else 'are'} left out."
        )
    return PairedComparison(
        difference=difference,
        cases=pairs,
        fixed=fixed,
        broken=broken,
        both_passed=both,
        both_failed=pairs - both - fixed - broken,
        change=(fixed - broken) / pairs,
        interval=Interval(low=low, high=high, confidence=CONFIDENCE, method=TANGO),
        detail=detail,
    )


def _points(share: float) -> str:
    return f"{share * 100:+.1f}"


def holm(chances: Mapping[str, float], level: float = 1 - CONFIDENCE) -> dict[str, float]:
    """The level at which each slice has to be judged, after Holm (1979).

    With 20 slices and no real change, a plain 5% level finds "a change" in about two of
    three runs. With these levels the chance of even one false alarm stays below 5%.
    """
    levels: dict[str, float] = {}
    still = level
    ordered = sorted(chances, key=lambda name: chances[name])
    for position, name in enumerate(ordered):
        step = level / (len(ordered) - position)
        if chances[name] >= step:
            still = 0.0  # Once one is not clear, none after it can be.
        levels[name] = step if still else 0.0
    return levels


# --- Scores that are not yes or no ----------------------------------------


def mean_interval(
    values: Sequence[float],
    groups: Sequence[str | None] | None = None,
    confidence: float = CONFIDENCE,
) -> Interval | None:
    """An interval for the mean of scores from 0 to 1. None with fewer than two values.

    A share of passes has its own method above. This one is for averages, such as the
    mean score of a judge that gives 1 to 5.
    """
    count = len(values)
    if count < 2:
        return None
    mean = sum(values) / count
    p = 1 - (1 - confidence) / 2
    members: dict[str, list[float]] = {}
    for index, value in enumerate(values):
        group = groups[index] if groups is not None else None
        members.setdefault(f"case:{index}" if group is None else f"group:{group}", []).append(value)
    size = len(members)
    if size < 2:
        return None
    spread = sum((sum(m) - len(m) * mean) ** 2 for m in members.values())
    error = math.sqrt(size / (size - 1) * spread) / count
    reach = t_quantile(p, size - 1) * error
    return Interval(
        low=max(0.0, mean - reach),
        high=min(1.0, mean + reach),
        confidence=confidence,
        method=T_GROUPS if size < count else T_MEAN,
    )


# --- How many cases a claim needs -----------------------------------------


def cases_without_failure(floor: float, confidence: float = CONFIDENCE) -> int:
    """How many cases have to pass, without one failure, to show a pass rate of `floor`."""
    if not 0 < floor < 1:
        raise ValueError("The floor is a share between 0 and 1.")
    count = max(1, math.floor(math.log(1 - confidence) / math.log(floor)) - 1)
    while lowest_pass_rate(count, count, confidence) < floor:
        count += 1
    return count


class FloorVerdict(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_ENOUGH = "not_enough"


@dataclass(frozen=True, slots=True, kw_only=True)
class FloorCheck:
    verdict: FloorVerdict
    limit: float
    """With 95% confidence the true rate is not lower."""
    missing: int | None
    """How many more cases are needed, if they go like those so far. None when more cases
    would not help."""


def against_floor(
    outcomes: Sequence[bool], floor: float, groups: Sequence[str | None] | None = None
) -> FloorCheck:
    """Whether a rate is shown to be at least `floor`.

    It passes only when the lower limit reaches the floor. A rate below the floor fails, as
    soon as there are so many cases that a pass was possible, or when even the upper limit
    is below. Everything else is "not enough".
    """
    least = cases_without_failure(floor)
    if not outcomes:
        return FloorCheck(verdict=FloorVerdict.NOT_ENOUGH, limit=0.0, missing=least)
    worth = effective(outcomes, groups)
    rate = worth.passed / worth.cases
    limit = lowest_pass_rate(worth.passed, worth.cases)
    if limit >= floor:
        return FloorCheck(verdict=FloorVerdict.PASSED, limit=limit, missing=0)
    highest = 1 - lowest_pass_rate(worth.cases - worth.passed, worth.cases)
    if highest < floor or (rate < floor and worth.cases >= least):
        return FloorCheck(verdict=FloorVerdict.FAILED, limit=limit, missing=None)
    needed = least if rate < floor else cases_needed(floor, rate)
    if needed is None:
        return FloorCheck(verdict=FloorVerdict.NOT_ENOUGH, limit=limit, missing=None)
    # Related cases count for less, so more of them are needed.
    real = math.ceil(needed * len(outcomes) / worth.cases)
    return FloorCheck(
        verdict=FloorVerdict.NOT_ENOUGH, limit=limit, missing=max(1, real - len(outcomes))
    )


def pairs_needed(
    fixed: int, broken: int, pairs: int, margin: float, *, at_most: int = 1_000_000
) -> int | None:
    """How many cases show that a model is at most `margin` behind, if more of them go like
    those so far. None when it is further behind already, because more would not help."""
    if (fixed - broken) / pairs <= -margin:
        return None

    def enough(count: int) -> bool:
        grown = count / pairs
        low, _ = paired_interval(round(fixed * grown), round(broken * grown), count)
        return low >= -margin

    high = pairs
    while not enough(high):
        high *= 2
        if high > at_most:
            return None
    low = max(pairs, high // 2)
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (low, middle) if enough(middle) else (middle, high)
    return high


def cases_needed(
    floor: float, rate: float, confidence: float = CONFIDENCE, *, at_most: int = 1_000_000
) -> int | None:
    """How many cases show a pass rate of at least `floor` when `rate` of them pass.

    None when `rate` is not above the floor, because then no number of cases is enough.
    """
    if rate >= 1:
        return cases_without_failure(floor, confidence)
    if rate <= floor:
        return None

    def enough(count: int) -> bool:
        return lowest_pass_rate(rate * count, count, confidence) >= floor

    high = 1
    while not enough(high):
        high *= 2
        if high > at_most:
            return None
    low = high // 2
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (low, middle) if enough(middle) else (middle, high)
    return high

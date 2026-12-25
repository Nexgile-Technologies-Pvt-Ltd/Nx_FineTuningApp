"""E16.5: the statistics, against SciPy, published examples and simulations."""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import Difference
from nx_engine.modules.evaluation import stats

REFERENCE = json.loads(
    (Path(__file__).parents[5] / "fixtures/evaluation/statistics/scipy.json").read_text("utf-8")
)


# --- Against a known library ----------------------------------------------


@pytest.mark.parametrize("row", REFERENCE["passed_cases_low_high_onesidedlow"], ids=str)
def test_exact_interval_agrees_with_scipy(row: list[float]) -> None:
    passed, cases, low, high, one_sided = row
    assert stats.pass_interval(passed, cases) == pytest.approx((low, high), abs=1e-10)
    assert stats.lowest_pass_rate(passed, cases) == pytest.approx(one_sided, abs=1e-10)


@pytest.mark.parametrize("row", REFERENCE["mcnemar_fixed_broken_p"], ids=str)
def test_mcnemar_agrees_with_scipy(row: list[float]) -> None:
    fixed, broken, chance = row
    assert stats.mcnemar(int(fixed), int(broken)) == pytest.approx(chance, abs=1e-12)


@pytest.mark.parametrize("row", REFERENCE["t_p_degrees_quantile"], ids=str)
def test_t_quantile_agrees_with_scipy(row: list[float]) -> None:
    p, degrees, quantile = row
    assert stats.t_quantile(p, degrees) == pytest.approx(quantile, rel=1e-9)


# --- Against published examples -------------------------------------------


def test_the_numbers_of_the_requirements() -> None:
    assert stats.highest_failure_rate(0, 500) == pytest.approx(0.006, abs=0.0001)
    assert stats.highest_failure_rate(0, 100) == pytest.approx(0.03, abs=0.001)
    perfect = stats.score([True] * 500)
    assert perfect.rate == 1.0
    assert perfect.failure_limit == pytest.approx(0.00597, abs=0.00001)
    assert perfect.interval is not None
    assert perfect.interval.high == 1.0
    assert perfect.interval.low < 1.0


def test_tango_agrees_with_the_examples_in_his_paper() -> None:
    """Tango (1998), sections 6.1 and 6.2: 90% limits for 44 pairs, 95% limits for 32 pairs."""
    low, _ = stats.paired_interval(0, 1, 44, confidence=0.90)
    assert low == pytest.approx(-0.096, abs=0.0005)
    assert stats.paired_interval(9, 3, 32) == pytest.approx((-0.027, 0.390), abs=0.0005)


# --- How often the intervals hold -----------------------------------------


@pytest.mark.parametrize("cases", [5, 30, 120])
def test_the_exact_interval_holds_at_least_as_often_as_it_says(cases: int) -> None:
    """No chance needed: add up the probability of every result whose interval holds."""
    for step in range(1, 40):
        rate = step / 40
        holds = 0.0
        for passed in range(cases + 1):
            low, high = stats.pass_interval(passed, cases)
            if low <= rate <= high:
                holds += math.comb(cases, passed) * rate**passed * (1 - rate) ** (cases - passed)
        assert holds >= 0.95 - 1e-9


@pytest.mark.parametrize(
    ("fixed", "broken", "pairs"), [(0.05, 0.05, 60), (0.15, 0.05, 60), (0.02, 0.08, 100)]
)
def test_the_paired_interval_holds_about_as_often_as_it_says(
    fixed: float, broken: float, pairs: int
) -> None:
    chance = random.Random(7)
    known: dict[tuple[int, int], bool] = {}
    holds = 0
    for _ in range(2000):
        draws = [chance.random() for _ in range(pairs)]
        b = sum(d < fixed for d in draws)
        c = sum(fixed <= d < fixed + broken for d in draws)
        if (b, c) not in known:
            low, high = stats.paired_interval(b, c, pairs)
            known[b, c] = low <= fixed - broken <= high
        holds += known[b, c]
    assert 0.93 <= holds / 2000 <= 0.98


def test_related_cases_need_the_wider_interval() -> None:
    """20 documents with 10 questions each, and a document is mostly all right or all wrong."""
    chance = random.Random(11)
    plain = grouped = 0
    runs = 300
    for _ in range(runs):
        outcomes, groups = [], []
        for document in range(20):
            rate = chance.choice([0.5, 1.0])  # The true pass rate is 75%.
            outcomes += [chance.random() < rate for _ in range(10)]
            groups += [f"doc-{document}"] * 10
        low, high = stats.pass_interval(sum(outcomes), len(outcomes))
        plain += low <= 0.75 <= high
        found = stats.score(outcomes, groups=groups).interval
        assert found is not None
        grouped += found.low <= 0.75 <= found.high
    assert plain / runs < 0.90
    assert grouped / runs >= 0.94


# --- Scores ---------------------------------------------------------------


def test_zero_cases_give_no_number() -> None:
    nothing = stats.score([])
    assert (nothing.rate, nothing.interval, nothing.failure_limit) == (None, None, None)
    compared = stats.compare({}, {})
    assert compared.change is None
    assert compared.interval is None
    assert compared.difference is Difference.NOT_ENOUGH_CASES


def test_errors_count_as_not_passed_and_are_named() -> None:
    found = stats.score([True, True, False, False], errors=1)
    assert (found.passed, found.failed, found.errors, found.rate) == (2, 1, 1, 0.5)
    assert any("ended without a grade" in w for w in found.warnings)


def test_perfect_groups_come_with_a_warning() -> None:
    found = stats.score([True] * 50, groups=[f"doc-{n % 5}" for n in range(50)])
    limit = stats.highest_failure_rate(0, 5)
    assert any(f"up to {limit:.1%}" in w for w in found.warnings)


def test_cases_without_a_group_stand_alone() -> None:
    outcomes = [True, False] * 20
    assert stats.score(outcomes, groups=[None] * 40) == stats.score(outcomes)


# --- Comparisons ----------------------------------------------------------


def pairs(fixed: int, broken: int, same: int) -> tuple[dict[str, bool], dict[str, bool]]:
    subject, reference = {}, {}
    for number in range(fixed + broken + same):
        key = str(number)
        subject[key] = number < fixed or number >= fixed + broken
        reference[key] = number >= fixed
    return subject, reference


@pytest.mark.parametrize(
    ("fixed", "broken", "same", "expected"),
    [
        (12, 1, 200, Difference.BETTER),
        (1, 12, 200, Difference.WORSE),
        (5, 5, 200, Difference.NO_CLEAR_DIFFERENCE),
        (0, 0, 200, Difference.NO_CLEAR_DIFFERENCE),
        (1, 0, 10, Difference.NOT_ENOUGH_CASES),
        (0, 0, 3, Difference.NOT_ENOUGH_CASES),
    ],
)
def test_the_four_answers(fixed: int, broken: int, same: int, expected: Difference) -> None:
    found = stats.compare(*pairs(fixed, broken, same), who="the live version")
    assert found.difference is expected
    assert (found.fixed, found.broken) == (fixed, broken)
    assert "live version" in found.detail


def test_different_cases_are_never_compared() -> None:
    found = stats.compare({"a": True, "b": True}, {"a": True, "c": False})
    assert found.difference is Difference.NOT_COMPARABLE
    assert found.change is None


def test_many_slices_do_not_raise_false_alarms() -> None:
    """20 slices without any real change. A plain 5% level would cry wolf too often."""
    chance = random.Random(3)
    plain = careful = 0
    runs = 300
    for _ in range(runs):
        chances = {}
        for name in range(20):
            changed = [chance.random() < 0.5 for _ in range(40)]
            chances[str(name)] = stats.mcnemar(sum(changed), 40 - sum(changed))
        levels = stats.holm(chances)
        plain += any(p < 0.05 for p in chances.values())
        careful += any(chances[name] < levels[name] for name in chances)
    assert plain / runs > 0.3
    assert careful / runs <= 0.05


def test_holm_by_hand() -> None:
    levels = stats.holm({"a": 0.01, "b": 0.04, "c": 0.03})
    assert levels["a"] == pytest.approx(0.05 / 3)
    assert levels["b"] == levels["c"] == 0.0  # 0.03 is not below 0.05 / 2.


# --- Values, and how many cases are needed --------------------------------


def test_values_use_another_method_with_its_own_name() -> None:
    values = [0.2, 0.4, 0.6, 0.8, 1.0]
    found = stats.mean_interval(values)
    assert found is not None
    assert found.method == stats.T_MEAN
    error = math.sqrt(sum((v - 0.6) ** 2 for v in values) / 4 / 5)
    assert found.low == pytest.approx(0.6 - 2.776445 * error, abs=1e-5)
    assert stats.mean_interval([0.5]) is None
    grouped = stats.mean_interval(values, ["a", "a", "b", "b", None])
    assert grouped is not None
    assert grouped.method == stats.T_GROUPS


def test_how_many_cases_a_claim_needs() -> None:
    assert stats.cases_without_failure(0.80) == 14
    assert stats.cases_without_failure(0.95) == 59
    needed = stats.cases_needed(0.80, 0.90)
    assert needed is not None
    assert stats.lowest_pass_rate(0.9 * needed, needed) >= 0.80
    assert stats.lowest_pass_rate(0.9 * (needed - 1), needed - 1) < 0.80
    assert stats.cases_needed(0.80, 0.75) is None
    assert stats.cases_needed(0.95, 1.0) == 59


# --- Against a floor --------------------------------------------------------


@pytest.mark.parametrize(
    ("passed", "cases", "verdict", "missing"),
    [
        (0, 0, stats.FloorVerdict.NOT_ENOUGH, 14),
        (14, 14, stats.FloorVerdict.PASSED, 0),  # 0.8 ** 14 is below 5%, and 0.8 ** 13 is not.
        (13, 13, stats.FloorVerdict.NOT_ENOUGH, 1),
        (5, 5, stats.FloorVerdict.NOT_ENOUGH, 9),
        (1, 2, stats.FloorVerdict.NOT_ENOUGH, 12),  # Below the floor, and by chance perhaps.
        (0, 2, stats.FloorVerdict.FAILED, None),  # Even the upper limit is below 80%.
        (15, 20, stats.FloorVerdict.FAILED, None),
        (17, 20, stats.FloorVerdict.NOT_ENOUGH, None),
        (90, 100, stats.FloorVerdict.PASSED, 0),
        (80, 100, stats.FloorVerdict.NOT_ENOUGH, None),  # At the floor itself no number helps.
    ],
)
def test_a_floor_is_reached_only_when_it_is_shown(
    passed: int, cases: int, verdict: stats.FloorVerdict, missing: int | None
) -> None:
    outcomes = [True] * passed + [False] * (cases - passed)
    found = stats.against_floor(outcomes, 0.8)
    assert found.verdict is verdict
    if (passed, cases) == (17, 20):
        # More cases like these do show it, at the number that `cases_needed` gives.
        assert found.missing == (stats.cases_needed(0.8, 0.85) or 0) - 20
    else:
        assert found.missing == missing


def test_related_cases_need_more_for_a_floor() -> None:
    outcomes = ([True] * 10 + [False] * 0) * 8 + [False] * 5 + [True] * 5
    groups = [f"document {number // 10}" for number in range(90)]
    assert stats.against_floor(outcomes, 0.8).verdict is stats.FloorVerdict.PASSED
    related = stats.against_floor(outcomes, 0.8, groups)
    assert related.verdict is stats.FloorVerdict.NOT_ENOUGH
    assert related.missing is not None and related.missing > 0

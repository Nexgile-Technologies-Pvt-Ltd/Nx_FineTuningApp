"""Which option is suggested. All results here are made up (#62)."""

from __future__ import annotations

from typing import Any

from nx_engine.contracts.pricing import Money
from nx_engine.modules.fit.options.compare import FitOptionKind, Measured, compare


def made_up(
    kind: FitOptionKind, passed: int, *, cost: int | Money | None = 100, **more: Any
) -> Measured:
    """200 cases with an interval of 5 points on each side."""
    values: dict[str, Any] = {
        "key": kind.value,
        "kind": kind,
        "label": f"Sample {kind.value}",
        "cases": 200,
        "passed": passed,
        "errors": 0,
        "rate": passed / 200,
        "low": passed / 200 - 0.05,
        "high": passed / 200 + 0.05,
        "passes": passed >= 160,
        "cost": Money(cost, "USD") if isinstance(cost, int) else cost,
    }
    return Measured(**(values | more))


CURRENT, IMPROVED = FitOptionKind.CURRENT_PROMPT, FitOptionKind.IMPROVED_PROMPT
SMALL, RETRIEVAL = FitOptionKind.SMALL_MODEL, FitOptionKind.RETRIEVAL


def test_equal_within_the_interval_suggests_the_cheaper_one() -> None:
    found = compare([made_up(IMPROVED, 184, cost=900_000), made_up(SMALL, 178, cost=50_000)])
    assert found.suggested == SMALL
    assert found.as_good == (IMPROVED, SMALL)
    assert "the intervals overlap, and it costs more" in found.detail


def test_a_clearly_better_option_wins_over_a_cheaper_one() -> None:
    found = compare([made_up(IMPROVED, 196, cost=900_000), made_up(SMALL, 162, cost=1)])
    assert found.suggested == IMPROVED
    assert found.as_good == (IMPROVED,)


def test_same_cost_suggests_the_option_with_less_work() -> None:
    found = compare([made_up(RETRIEVAL, 180), made_up(CURRENT, 178)])
    assert found.suggested == CURRENT


def test_an_unknown_cost_is_never_called_cheaper() -> None:
    found = compare([made_up(CURRENT, 180, cost=None), made_up(SMALL, 176, cost=5)])
    assert found.suggested == SMALL
    assert "The cost of Sample current_prompt is not known." in found.detail
    found = compare([made_up(CURRENT, 176, cost=None), made_up(SMALL, 180, cost=None)])
    assert found.suggested == SMALL
    assert "cannot say which one is cheaper" in found.detail


def test_two_currencies_are_not_compared() -> None:
    dollars = made_up(CURRENT, 180, cost=900)
    euros = made_up(SMALL, 176, cost=Money(1, "EUR"))
    found = compare([dollars, euros])
    assert found.suggested == CURRENT
    assert "different currencies" in found.detail


def test_nothing_passes() -> None:
    found = compare([made_up(CURRENT, 100), made_up(SMALL, 120)])
    assert found.suggested is None
    assert found.headline == "No option passes the test."
    assert found.detail == "The best one is Sample small_model, with 120 of 200 cases."


def test_without_rules_nobody_says_that_it_is_good_enough() -> None:
    found = compare([made_up(CURRENT, 199, passes=None), made_up(SMALL, 120, passes=None)])
    assert found.suggested is None
    assert "cannot say whether this is good enough" in found.detail


def test_no_result_yet() -> None:
    assert compare([]).headline == "No option has a result yet."
    empty = made_up(CURRENT, 0, cases=0, rate=None, low=None, high=None, passes=False)
    assert compare([empty]).suggested is None


def test_the_order_of_the_options_changes_nothing() -> None:
    options = [
        made_up(CURRENT, 176),
        made_up(IMPROVED, 184),
        made_up(SMALL, 180),
        made_up(RETRIEVAL, 188),
    ]
    assert compare(options).suggested == compare(options[::-1]).suggested == CURRENT

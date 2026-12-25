"""The measure of agreement, against a published example and simulated experts."""

from __future__ import annotations

import random

import pytest
from nx_engine.modules.datasets.agreement import Agreement, agreement, unclear_points

# Section C of Krippendorff's paper (the link is in `agreement.py`). A point is a missing value.
EXAMPLE = (
    "1 2 3 3 2 1 4 1 2 . . .",
    "1 2 3 3 2 2 4 1 2 5 . 3",
    ". 3 3 3 2 3 4 2 2 5 1 .",
    "1 2 3 3 2 4 4 1 2 5 1 .",
)


def test_the_published_example_gives_the_published_number() -> None:
    columns = zip(*(line.split() for line in EXAMPLE), strict=True)
    found = agreement([[value for value in column if value != "."] for column in columns])
    assert found.alpha == pytest.approx(0.743, abs=0.0005)
    assert (found.rows, found.answers) == (11, 40)


def test_equal_answers_give_one_and_opposite_ones_less_than_zero() -> None:
    assert agreement([["yes", "yes"], ["no", "no"]]).alpha == 1
    turned = agreement([["yes", "no"], ["no", "yes"]])
    assert turned.alpha is not None and turned.alpha < 0
    assert turned.same == 0


def test_without_two_answers_there_is_no_agreement() -> None:
    assert agreement([]) == Agreement()
    assert agreement([["yes"], ["no"], []]) == Agreement()


def test_when_everybody_always_says_the_same_there_is_nothing_to_compare_with() -> None:
    found = agreement([["yes", "yes"]] * 30)
    assert found.alpha is None
    assert found.unanimous and found.lopsided


def simulated(rate: float, good: float, rows: int = 20_000, experts: int = 2) -> Agreement:
    """Each row is good or not. An expert says so with this rate, and guesses otherwise, with
    the same share of good rows. Alpha of two such experts is then the rate squared."""
    rng = random.Random(105)
    out = []
    for _ in range(rows):
        truth = rng.random() < good
        out.append([truth if rng.random() < rate else rng.random() < good for _ in range(experts)])
    return agreement(out)


@pytest.mark.parametrize("rate", [0.0, 0.5, 0.8, 0.95, 1.0])
@pytest.mark.parametrize("experts", [2, 3])
def test_experts_with_a_known_rate_of_agreement(rate: float, experts: int) -> None:
    found = simulated(rate, good=0.6, experts=experts)
    assert found.alpha == pytest.approx(rate**2, abs=0.02)
    assert not found.lopsided


def test_nearly_always_the_same_answer_is_marked_because_it_can_mislead() -> None:
    # 49 of 50 rows have equal answers, and still alpha is below zero.
    found = agreement([["yes", "yes"]] * 49 + [["yes", "no"]])
    assert found.same == 49
    assert found.alpha is not None and found.alpha < 0.01
    assert found.lopsided
    # Two experts who guess agree on most rows, too, because nearly all are good.
    guessed = simulated(0.0, good=0.95)
    assert guessed.same / guessed.rows > 0.9
    assert guessed.alpha == pytest.approx(0, abs=0.03)
    assert guessed.lopsided


def test_a_point_is_unclear_when_experts_see_it_differently() -> None:
    found = unclear_points(
        {
            "a": [[2], []],
            "b": [[2, 3], [3]],
            "c": [[1], [1]],
            "d": [[], [2], [2]],
            "e": [[], []],
        }
    )
    assert [(it.point, it.split, it.named) for it in found] == [(2, 3, 3)]
    assert found[0].rows == ("a", "b", "d")
    both = unclear_points({"a": [[1], [2]], "b": [[1], [1]]})
    assert [(it.point, it.split, it.named) for it in both] == [(1, 1, 2), (2, 1, 1)]
    assert not unclear_points({})

"""Which settings come next, which trials are weak, and what a lead is worth."""

from __future__ import annotations

import pytest

from nx_engine.fakes.training import Scenario, sample_events, sample_spec

from ..search import (
    Course,
    Measured,
    SearchRange,
    Tried,
    Values,
    changes_for,
    course_of,
    expected_seconds,
    highest,
    is_weak,
    next_values,
    ranked,
    seconds_for,
    spread_of,
)

RATE = "stages[0].settings.learning_rate"
RANK = "adapter.rank"
RANGES = [
    SearchRange(field=RATE, low=2e-5, high=5e-4),
    SearchRange(field=RANK, low=8, high=64),
    SearchRange(field="stages[0].settings.epochs", low=1, high=3),
]


def series(count: int, *, seed: int = 42) -> list[Values]:
    found: list[Values] = []
    for number in range(1, count + 1):
        values = next_values(number, RANGES, sample_spec(), seed, found)
        assert values is not None
        found.append(values)
    return found


def test_the_same_seed_tries_the_same_settings() -> None:
    tried = series(20)
    assert tried == series(20)
    assert tried != series(20, seed=7)
    base = sample_spec()
    assert tried[0] == {
        RATE: base.stages[0].settings.learning_rate,
        RANK: base.adapter.rank,
        "stages[0].settings.epochs": base.stages[0].settings.epochs,
    }, "the first one has the recommended settings"
    for values in tried[1:]:
        for one in RANGES:
            assert one.low <= float(values[one.field]) <= one.high
        assert values[RANK] in (8, 16, 32, 64)
    rates = sorted(float(values[RATE]) for values in tried)
    assert rates[len(rates) // 2] < 2e-4, "small rates are tried as often as large ones"


def test_a_search_ends_when_every_value_was_tried() -> None:
    ranks = [SearchRange(field=RANK, low=8, high=16)]
    tried: list[Values] = [{RANK: 8}, {RANK: 16}]
    assert next_values(3, ranks, sample_spec(), 42, tried) is None


def test_alpha_keeps_its_share_of_the_rank() -> None:
    base = sample_spec()
    share = base.adapter.alpha / base.adapter.rank
    assert changes_for({RANK: 64}, base) == {RANK: 64, "adapter.alpha": 64 * share}
    assert changes_for({RATE: 1e-4}, base) == {RATE: 1e-4}


def test_the_estimate_is_for_the_largest_trial() -> None:
    base = sample_spec()
    low = [SearchRange(field=RANK, low=1, high=2)]
    assert highest(low, base) == {RANK: base.adapter.rank}, "the first trial counts too"
    assert highest(RANGES, base)[RANK] == 64


@pytest.mark.parametrize(
    ("mine", "others", "weak"),
    [
        (((0.2, 9.0),), 3, False),  # too early to say anything
        (((0.2, 2.0), (0.4, 1.9)), 2, False),  # too few others
        (((0.2, 2.0), (0.4, 1.9)), 3, True),
        (((0.2, 2.0), (0.4, 1.2)), 3, False),
        (((0.2, 1.2), (0.4, 9.0)), 3, False),  # the best checkpoint is what counts
    ],
)
def test_a_trial_is_weak_when_it_is_behind_the_median(
    mine: tuple[tuple[float, float], ...], others: int, weak: bool
) -> None:
    # At 40 per cent they had 1.1, 1.3 and 1.5. Later all of them were much better.
    then = [Course(((0.4, loss), (1.0, 0.5)), 1.0) for loss in (1.1, 1.3, 1.5)]
    assert is_weak(Course(mine, mine[-1][0]), then[:others]) is weak


def test_only_the_last_part_of_a_run_is_compared() -> None:
    events = sample_events(Scenario.WITH_PREFERENCES)
    course = course_of(events, 2)
    assert course.share == 1.0
    losses = {event.loss for event in events if event.type == "validation" and event.stage == 1}
    assert {loss for _, loss in course.checks} == losses


def tried(run_id: str, rate: float, loss: float) -> Tried:
    return Tried(run_id, {RATE: rate}, loss)


STEADY = Course(((0.5, 1.0), (0.75, 1.0), (1.0, 1.0)), 1.0)
JUMPY = Course(((0.5, 1.0), (0.75, 1.3), (1.0, 1.05)), 1.0)


def test_a_small_lead_can_be_chance() -> None:
    close = [tried("a", 1e-4, 1.000), tried("b", 2e-4, 1.005), tried("c", 3e-4, 1.4)]
    found = spread_of(close, STEADY)
    assert found is not None
    assert found.could_be_chance
    assert "only by chance" in found.detail
    assert found.next_step == "Try the best settings again with another seed."
    assert (found.lowest, found.second, found.median, found.highest) == (1.0, 1.005, 1.005, 1.4)

    clear = [tried("a", 1e-4, 1.0), tried("b", 2e-4, 1.2)]
    assert spread_of(clear, STEADY).could_be_chance is False  # type: ignore[union-attr]
    # The same lead says nothing when the loss jumps by more than that from check to check.
    assert spread_of(clear, JUMPY).could_be_chance is True  # type: ignore[union-attr]
    assert spread_of(clear[:1], STEADY) is None


def test_a_second_seed_says_how_much_is_chance() -> None:
    trials = [tried("a", 1e-4, 1.0), tried("b", 2e-4, 1.05), tried("c", 1e-4, 1.2)]
    assert [group[0].run_id for group in ranked(trials)] == ["b", "a"], "by the mean of the seeds"
    apart = [tried("a", 1e-4, 1.0), tried("b", 2e-4, 1.5), tried("c", 1e-4, 1.1)]
    found = spread_of(apart, STEADY)
    assert found is not None
    assert found.seeds == [1.0, 1.1]
    assert not found.could_be_chance
    assert found.next_step is None


def test_the_next_trial_is_expected_to_be_as_slow_as_the_slowest() -> None:
    assert expected_seconds(3, []) is None
    whole = [Measured(3, 1.0, 300), Measured(1, 0.5, 100)]
    assert expected_seconds(3, whole) == 600
    # Most of its time was the start of the worker.
    stopped = Measured(3, 0.1, 200)
    assert expected_seconds(3, [*whole, stopped]) == 600
    assert expected_seconds(3, [stopped]) == pytest.approx(2000)


def test_money_becomes_time() -> None:
    assert seconds_for(1_000_000, {"high_seconds": 3600, "cost_high_micros": 2_000_000}) == 1800
    assert seconds_for(1_000_000, {"high_seconds": 3600, "cost_high_micros": 0}) is None
    assert seconds_for(1_000_000, {"high_seconds": None, "cost_high_micros": 5}) is None


def test_a_range_has_to_go_up() -> None:
    for low, high in ((2, 2), (3, 2), (float("nan"), 2), (1, float("inf"))):
        with pytest.raises(ValueError, match="lower than the second"):
            SearchRange(field=RANK, low=low, high=high)

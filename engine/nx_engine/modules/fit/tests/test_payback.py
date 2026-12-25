"""The arithmetic of the estimate. The first test rebuilds the break-even numbers of
docs/requirements.md, section 2, from the list prices that ship with the app."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction

import pytest

from nx_engine.contracts.pricing import Pricing, TokenMix
from nx_engine.core import registry
from nx_engine.core.workspace import Workspace
from nx_engine.modules.fit.estimate.payback import (
    BreakEven,
    Case,
    CaseInput,
    FitCaseName,
    FitMissing,
    FitOutcome,
    Serving,
    break_even,
    judge,
    work_out,
)

DOLLAR = 1_000_000
BILLION = 1_000_000_000
DAY = datetime(2026, 12, 25, 12, tzinfo=UTC)
TWO_H100 = Serving(gpu_hour=Fraction(4_290_000), at_least=2)


@pytest.mark.parametrize(
    ("model", "path", "blended", "billions"),
    [
        ("claude-opus-5-6", "direct:anthropic", "7.20", "0.9"),
        ("claude-sonnet-5-6", "direct:anthropic", "3.60", "1.7"),
        ("openai/gpt-oss-120b", "direct:fireworks", "0.24", "26.1"),
        ("claude-haiku-5-5", "direct:anthropic", "0.18", "34.8"),
    ],
)
def test_the_published_break_even_numbers(
    workspace: Workspace, model: str, path: str, blended: str, billions: str
) -> None:
    book = registry.get(Pricing)
    _, price = book.blended(model, path, DAY, TokenMix("0.8", "0.2"))
    gpu = book.gpu_price("nvidia-h100-sxm5", "own_gpu:modal", DAY).require()
    assert price is not None
    assert price.exact_micros == Fraction(Decimal(blended)) * DOLLAR
    serving = Serving(gpu_hour=Fraction(gpu.hourly_micros), at_least=2)
    assert serving.per_month(2) == Fraction("6263.40") * DOLLAR

    found = break_even(price.exact_micros, serving)

    assert found is not None
    assert found.tokens is not None
    assert round(Decimal(found.tokens) / BILLION, 1) == Decimal(billions)
    assert found.gpus == 2


def test_at_the_break_even_volume_both_cost_the_same() -> None:
    price = Fraction(180_000)
    found = break_even(price, TWO_H100)
    assert found is not None
    assert found.volume is not None
    assert price * found.volume / 1_000_000 == TWO_H100.per_month(2)


def test_a_busy_time_needs_more_gpus() -> None:
    # 2.628 billion tokens a month are 1,000 a second on average
    serving = Serving(
        gpu_hour=Fraction(DOLLAR), tokens_per_second=Fraction(1500), peak_factor=Fraction(3)
    )
    assert serving.peak_speed(2_628_000_000) == 3000
    assert serving.gpus_for(2_628_000_000) == 2
    assert serving.gpus_for(2_628_000_001) == 3
    assert serving.busy_share(2_628_000_000, 2) == Fraction(1, 3)


def test_fewer_paid_hours_mean_a_higher_load_in_them() -> None:
    all_day = Serving(gpu_hour=Fraction(1))
    office = Serving(gpu_hour=Fraction(1), hours_per_month=Fraction(365, 2))
    assert office.peak_speed(BILLION) == 4 * all_day.peak_speed(BILLION)


def test_never_when_a_full_gpu_costs_more_than_it_saves() -> None:
    # a full GPU carries 262.8M tokens. At $0.18 for 1M tokens this is $47.30 against $3,131.70
    slow = Serving(gpu_hour=Fraction(4_290_000), at_least=2, tokens_per_second=Fraction(100))
    assert break_even(Fraction(180_000), slow) == BreakEven(volume=None)
    assert break_even(Fraction(0), TWO_H100) == BreakEven(volume=None)


def test_other_cost_can_need_another_gpu_before_it_pays() -> None:
    # one GPU saves 1 a month when it is full, so 2.5 of other cost needs three full ones
    serving = Serving(
        gpu_hour=Fraction(1),
        hours_per_month=Fraction(1),
        tokens_per_second=Fraction(2 * 1_000_000, 3600),
        other_per_month=Fraction(5, 2),
    )
    found = break_even(Fraction(1), serving)
    assert found == BreakEven(volume=Fraction(5_500_000), gpus=3)
    assert found.volume is not None
    assert serving.gpus_for(found.volume) == 3


def test_the_break_even_volume_is_the_smallest_one_that_pays() -> None:
    prices = [Fraction(n) for n in (1, 3, 7)]
    grid = itertools.product(prices, (1, 2, 3), (0, 1, 5), (None, 1, 2, 4), (1, 2))
    for price, at_least, other, millions, peak in grid:
        serving = Serving(
            gpu_hour=Fraction(2),
            hours_per_month=Fraction(1),
            at_least=at_least,
            other_per_month=Fraction(other),
            tokens_per_second=None if millions is None else Fraction(millions * 1_000_000, 3600),
            peak_factor=Fraction(peak),
        )
        found = break_even(price, serving)
        assert found is not None
        tried = [
            volume
            for volume in range(0, 60_000_001, 50_000)
            if price * volume / 1_000_000 >= (serving.per_month(serving.gpus_for(volume)) or 0)
        ]
        if found.volume is None:
            assert not tried, serving
        elif found.volume <= 60_000_000:
            assert 0 <= tried[0] - found.volume < 50_000, serving


def test_a_free_gpu_pays_from_the_first_token_and_an_unknown_price_gives_no_number() -> None:
    assert break_even(Fraction(180_000), Serving(gpu_hour=Fraction(0))) == BreakEven(
        volume=Fraction(0), gpus=1
    )
    assert break_even(Fraction(180_000), Serving(gpu_hour=None)) is None


def one(name: FitCaseName, billions: int, one_time: int) -> Case:
    given = CaseInput(name=name, volume=billions * BILLION, one_time=Fraction(one_time * DOLLAR))
    case = work_out(given, Fraction(7_200_000), TWO_H100, months=12)
    assert case is not None
    return case


def test_payback_counts_the_one_time_cost() -> None:
    case = one(FitCaseName.EXPECTED, 1, 1873)
    assert case.replaced_per_month == 7200 * DOLLAR
    assert case.saving_per_month == Fraction("936.60") * DOLLAR
    assert case.net == Fraction("936.60") * 12 * DOLLAR - 1873 * DOLLAR
    assert case.payback_months is not None
    assert round(case.payback_months, 2) == Decimal("2.00")
    assert one(FitCaseName.EXPECTED, 0, 10).payback_months is None


@pytest.mark.parametrize(
    ("volumes", "one_time", "missing", "outcome"),
    [
        ((1, 2, 3), 100, set(), FitOutcome.PAYS),
        # the low case may lose. The expected one decides, and the page shows both
        ((0, 1, 3), 100, set(), FitOutcome.PAYS),
        ((0, 0, 3), 100, set(), FitOutcome.UNCERTAIN),
        ((0, 0, 0), 100, set(), FitOutcome.DOES_NOT_PAY),
        # $936.60 a month never brings back $20,000 in 12 months
        ((1, 1, 1), 20_000, set(), FitOutcome.DOES_NOT_PAY),
        ((1, 2, 3), 100, {FitMissing.SPEED}, FitOutcome.UNCERTAIN),
        ((0, 0, 0), 100, {FitMissing.SPEED}, FitOutcome.DOES_NOT_PAY),
        ((1, 2, 3), 100, {FitMissing.TRAINING_COST}, FitOutcome.UNKNOWN),
    ],
)
def test_the_outcome(
    volumes: tuple[int, int, int], one_time: int, missing: set[FitMissing], outcome: FitOutcome
) -> None:
    cases = {
        name: one(name, volume, one_time) for name, volume in zip(FitCaseName, volumes, strict=True)
    }
    assert judge(cases, missing) is outcome


def test_no_volume_is_unknown_and_not_no() -> None:
    assert judge({}, {FitMissing.VOLUME}) is FitOutcome.UNKNOWN

"""The formulas in the contract, with exact results."""

from __future__ import annotations

import operator
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction

import pytest

from nx_engine.contracts.pricing import (
    GpuPrice,
    GpuUsage,
    Money,
    PathKind,
    PriceStatus,
    PricingError,
    PurchasePath,
    TokenMix,
    TokenPrice,
    TokenRates,
    TokenUsage,
    blend,
    gpu_cost,
    own_gpu_rate,
    percent,
    pick_price,
    token_cost,
)

DAY = date(2026, 12, 25)


def token_price(*rates: TokenRates, id: str = "p1", starts_on: date = DAY) -> TokenPrice:
    return TokenPrice(
        id=id,
        path=PurchasePath.parse("direct:test"),
        currency="USD",
        starts_on=starts_on,
        read_on=DAY,
        source_url="https://example.com/made-up-prices",
        model="made-up-model",
        rates=rates,
    )


def gpu_price(hourly_micros: int) -> GpuPrice:
    return GpuPrice(
        id="g1",
        path=PurchasePath.parse("own_gpu:test"),
        currency="USD",
        starts_on=DAY,
        read_on=DAY,
        source_url="https://example.com/made-up-prices",
        gpu="made-up-gpu",
        hourly_micros=hourly_micros,
    )


# FIT-4


@pytest.mark.parametrize(
    ("input_micros", "output_micros", "blended"),
    [
        (4_000_000, 20_000_000, 7_200_000),
        (2_000_000, 10_000_000, 3_600_000),
        (150_000, 600_000, 240_000),
        (100_000, 500_000, 180_000),
    ],
)
def test_the_blended_prices_in_the_requirements(
    input_micros: int, output_micros: int, blended: int
) -> None:
    result = blend(token_price(TokenRates(input_micros, output_micros)), TokenMix("0.8", "0.2"))
    assert result.exact_micros == blended
    assert result.per_million == Money(blended, "USD")


def test_a_blended_price_that_is_not_whole_stays_exact() -> None:
    result = blend(token_price(TokenRates(1, 2)), TokenMix("0.7", "0.3"))
    assert result.exact_micros == Fraction(13, 10)
    assert result.per_million == Money(1, "USD")


@pytest.mark.parametrize(
    ("shares", "total"), [(("0.8", "0.1"), "90%"), (("0.8", "0.3"), "110%"), (("0", "0"), "0%")]
)
def test_shares_that_miss_100_percent_are_refused_with_the_sum(
    shares: tuple[str, str], total: str
) -> None:
    with pytest.raises(PricingError) as refused:
        TokenMix(*shares)
    assert refused.value.code == "pricing.shares_not_100"
    assert total in refused.value.detail


def test_thirds_do_not_pass_as_100_percent() -> None:
    with pytest.raises(PricingError):
        TokenMix("0.333333", "0.666666")


@pytest.mark.parametrize("share", ["-0.1", "1.1", "NaN", "Infinity", "eighty"])
def test_a_share_outside_0_to_100_percent_is_refused(share: str) -> None:
    with pytest.raises(PricingError) as refused:
        TokenMix(share, "0.2")
    assert refused.value.code == "pricing.share_invalid"


def test_floating_point_is_refused() -> None:
    with pytest.raises(TypeError):
        TokenMix(0.8, 0.2)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Money(1.5, "USD")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Money.from_decimal(4.29, "USD")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        TokenRates(0.5, 1)  # type: ignore[arg-type]


def test_the_cached_rate_is_used_and_named() -> None:
    price = token_price(TokenRates(4_000_000, 20_000_000, cached_input_micros=200_000))
    result = blend(price, TokenMix("0.8", "0.2", cached_share_of_input="0.5"))
    # 0.8 × (0.5 × 4.00 + 0.5 × 0.20) + 0.2 × 20.00
    assert result.exact_micros == 5_680_000
    assert any("cached rate for 50%" in sentence for sentence in result.used)


def test_cached_input_without_a_price_counts_in_full_and_says_so() -> None:
    price = token_price(TokenRates(4_000_000, 20_000_000))
    result = blend(price, TokenMix("0.8", "0.2", cached_share_of_input="0.5"))
    assert result.exact_micros == 7_200_000
    assert any("No price for cached input" in sentence for sentence in result.used)


def test_long_prompts_use_the_long_rate_and_say_so() -> None:
    price = token_price(
        TokenRates(100_000, 500_000), TokenRates(500_000, 2_500_000, over_input_tokens=100_000)
    )
    short = blend(price, TokenMix("0.8", "0.2", typical_input_tokens=100_000))
    long = blend(price, TokenMix("0.8", "0.2", typical_input_tokens=100_001))
    silent = blend(price, TokenMix("0.8", "0.2"))
    assert short.exact_micros == 180_000
    assert long.exact_micros == 900_000
    assert "over 100,000 tokens" in long.used[0]
    assert silent.exact_micros == 180_000
    assert "no prompt length was given" in silent.used[0]


# Real use


def test_one_cheap_token_is_not_lost() -> None:
    price = token_price(TokenRates(100_000, 500_000))
    one = token_cost(price, TokenUsage(1, 0)).amount
    assert one == Money(0, "USD", 100_000)
    total = Money.zero("USD")
    for _ in range(1_000):
        total += one
    assert total == Money(100, "USD")
    assert total == token_cost(price, TokenUsage(1_000, 0)).amount


def test_the_parts_of_a_cost_add_up() -> None:
    price = token_price(TokenRates(4_000_000, 20_000_000, 200_000, 5_000_000))
    result = token_cost(price, TokenUsage(1_000, 100, 600, 300))
    assert [(line.label, line.quantity) for line in result.lines] == [
        ("Input tokens", 100),
        ("Cached input tokens", 600),
        ("Input tokens written to the cache", 300),
        ("Output tokens", 100),
    ]
    assert result.amount == Money(400 + 120 + 1_500 + 2_000, "USD")
    assert result.price_id == "p1"


def test_cached_tokens_without_a_cached_price_count_in_full() -> None:
    result = token_cost(token_price(TokenRates(4_000_000, 20_000_000)), TokenUsage(100, 0, 50))
    assert result.amount == Money(400, "USD")
    assert any("no price was entered" in sentence for sentence in result.used)


def test_more_cached_than_input_tokens_is_refused() -> None:
    with pytest.raises(PricingError) as refused:
        TokenUsage(100, 0, 101)
    assert refused.value.code == "pricing.cached_more_than_input"


def test_several_requests_use_their_average_length_and_say_so() -> None:
    price = token_price(TokenRates(1, 1), TokenRates(2, 2, over_input_tokens=100))
    assert token_cost(price, TokenUsage(200, 0, requests=2)).lines[0].rate_micros == 1
    result = token_cost(price, TokenUsage(202, 0, requests=2))
    assert result.lines[0].rate_micros == 2
    assert any("average prompt length of 2 requests" in sentence for sentence in result.used)


def test_two_gpus_for_a_month() -> None:
    month = gpu_cost(gpu_price(4_290_000), GpuUsage(2, 730 * 3_600))
    assert month.amount == Money(6_263_400_000, "USD")


def test_gpu_seconds_round_at_a_millionth_of_a_micro_unit() -> None:
    result = gpu_cost(gpu_price(1), GpuUsage(1, 1))
    assert result.amount == Money(0, "USD", 278)  # 1,000,000 ÷ 3,600 = 277.8


def test_the_price_of_own_gpus_shows_its_assumptions() -> None:
    rate = own_gpu_rate(gpu_price(4_290_000), 2, "730", 20_000_000_000)
    assert rate.per_million == Money(313_170, "USD")
    assert rate.assumptions == "2 GPUs for 730 hours, for 20,000,000,000 tokens."


def test_idle_gpus_have_no_token_price() -> None:
    with pytest.raises(PricingError) as refused:
        own_gpu_rate(gpu_price(4_290_000), 2, "730", 0)
    assert refused.value.code == "pricing.tokens_missing"


def test_own_gpus_cannot_have_a_typed_token_price() -> None:
    with pytest.raises(PricingError) as refused:
        TokenPrice(
            id="p",
            path=PurchasePath(PathKind.OWN_GPU, "datacentre"),
            currency="USD",
            starts_on=DAY,
            read_on=DAY,
            source_url=None,
            model="m",
            rates=(TokenRates(1, 1),),
        )
    assert refused.value.code == "pricing.own_gpu_needs_hours"


# Choosing


def test_two_prices_from_the_same_day_need_a_choice() -> None:
    first = token_price(TokenRates(1, 1), id="a")
    second = token_price(TokenRates(2, 2), id="b")
    answer = pick_price([second, first], "a model", datetime(2026, 12, 26, tzinfo=UTC), DAY)
    assert answer.status is PriceStatus.NEEDS_CHOICE
    assert answer.price is None
    assert answer.candidates == (first, second)


def test_the_day_is_counted_in_utc() -> None:
    price = token_price(TokenRates(1, 1))
    late_in_new_york = datetime.fromisoformat("2026-12-24T19:00:00-05:00")
    assert pick_price([price], "a model", late_in_new_york, DAY).known


@pytest.mark.parametrize(("days", "marked"), [(90, False), (91, True)])
def test_a_price_is_marked_after_90_days(days: int, marked: bool) -> None:
    price = token_price(TokenRates(1, 1))
    today = date.fromordinal(DAY.toordinal() + days)
    at = datetime(today.year, today.month, today.day, tzinfo=UTC)
    assert pick_price([price], "a model", at, today).needs_check is marked


# Money


def test_money_adds_and_compares_exactly() -> None:
    assert Money(1, "USD", 999_999) + Money(0, "USD", 1) == Money(2, "USD")
    assert Money(1, "USD") - Money(1, "USD", 1) == Money(-1, "USD", 999_999)
    assert -Money(1, "USD", 1) == Money(-2, "USD", 999_999)
    assert Money(1, "USD") < Money(1, "USD", 1) <= Money(2, "USD")
    assert Money(2, "USD") > Money(1, "USD", 1)
    assert Money(-2, "USD", 999_999).to_decimal() == Decimal("-0.000001000001")


@pytest.mark.parametrize(
    ("amount", "shown"),
    [
        (Money(1_234_500_000, "USD"), "1,234.50 USD"),
        (Money(0, "EUR"), "0.00 EUR"),
        (Money(450, "USD"), "0.000450 USD"),
        (Money(6_263_400_000, "USD"), "6,263.40 USD"),
        (Money(0, "USD", 1), "less than 0.000001 USD"),
        (Money(-5_000_000, "USD"), "-5.00 USD"),
        (Money(10**34, "USD"), "10,000,000,000,000,000,000,000,000,000.00 USD"),
    ],
)
def test_money_in_a_sentence(amount: Money, shown: str) -> None:
    assert amount.show() == shown


def test_currencies_never_mix() -> None:
    for combine in (operator.add, operator.sub, operator.lt):
        with pytest.raises(PricingError) as refused:
            combine(Money(1, "USD"), Money(1, "EUR"))
        assert refused.value.code == "pricing.currency_mismatch"


def test_very_large_amounts_stay_exact() -> None:
    amount = Money(10**40 + 1, "USD", 1)
    assert amount.to_decimal() == Decimal("10000000000000000000000000000000000.000001000001")
    assert amount.rounded() == Money(10**40 + 1, "USD")


@pytest.mark.parametrize(
    ("text", "micros"), [("4.29", 4_290_000), ("0.000001", 1), (" 12 ", 12_000_000), ("1e3", 10**9)]
)
def test_an_amount_with_a_decimal_point_is_read_exactly(text: str, micros: int) -> None:
    assert Money.from_decimal(text, "USD") == Money(micros, "USD")


def test_a_seventh_decimal_place_is_refused_and_not_cut() -> None:
    with pytest.raises(PricingError) as refused:
        Money.from_decimal("0.0046875", "USD")
    assert refused.value.code == "pricing.amount_too_fine"


@pytest.mark.parametrize("text", ["", "4,29", "about 4", "NaN"])
def test_text_that_is_not_an_amount_is_refused(text: str) -> None:
    with pytest.raises(PricingError) as refused:
        Money.from_decimal(text, "USD")
    assert refused.value.code == "pricing.amount_invalid"


@pytest.mark.parametrize("currency", ["usd", "US", "$", "DOLLAR", ""])
def test_a_currency_needs_its_code(currency: str) -> None:
    with pytest.raises(PricingError):
        Money(1, currency)


def test_percent() -> None:
    assert percent(Decimal("0.8")) == "80%"
    assert percent(Fraction(1, 3)) == "33.3333%"


# Ways of buying


@pytest.mark.parametrize(
    "path", ["direct:anthropic", "cloud_region:aws-bedrock:eu-central-1", "own_gpu:modal"]
)
def test_a_way_of_buying_survives_the_round_trip(path: str) -> None:
    assert str(PurchasePath.parse(path)) == path


@pytest.mark.parametrize("path", ["direct", "direct:", "gift:x", "direct:A B", "a:b:c:d"])
def test_a_wrong_way_of_buying_is_refused(path: str) -> None:
    with pytest.raises(PricingError) as refused:
        PurchasePath.parse(path)
    assert refused.value.code == "pricing.path_invalid"


def test_a_cloud_region_needs_its_region() -> None:
    with pytest.raises(PricingError) as refused:
        PurchasePath.parse("cloud_region:aws-bedrock")
    assert refused.value.code == "pricing.path_needs_region"

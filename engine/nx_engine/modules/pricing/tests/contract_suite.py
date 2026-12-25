"""What every price book must do. The stand-in and the real one both run these tests.

A subclass gives a ``book`` fixture that holds the made-up sample prices.
"""

from __future__ import annotations

from datetime import UTC, datetime
from fractions import Fraction

import pytest

from nx_engine.contracts.pricing import (
    Money,
    PriceStatus,
    Pricing,
    PricingError,
    TokenMix,
)
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_EURO,
    SAMPLE_GPU,
    SAMPLE_LARGE,
    SAMPLE_OLD,
    SAMPLE_OPEN,
    SAMPLE_OWN_GPU,
    SAMPLE_REGION,
    SAMPLE_SMALL,
    SAMPLE_UNPRICED,
)

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
OCTOBER = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)
JUNE = datetime(2026, 6, 1, tzinfo=UTC)
MIX = TokenMix("0.8", "0.2")


class PricingContractSuite:
    def test_it_offers_the_whole_contract(self, book: Pricing) -> None:
        assert isinstance(book, Pricing)

    def test_the_price_of_today(self, book: Pricing) -> None:
        answer = book.price(SAMPLE_LARGE, SAMPLE_DIRECT, NOW)
        assert answer.known
        assert answer.require().rates[0].input_micros == 4_000_000

    def test_an_earlier_date_gives_the_price_of_that_date(self, book: Pricing) -> None:
        answer = book.price(SAMPLE_LARGE, SAMPLE_DIRECT, OCTOBER)
        assert answer.require().rates[0].input_micros == 5_000_000

    def test_before_the_first_price_the_answer_is_unknown(self, book: Pricing) -> None:
        answer = book.price(SAMPLE_LARGE, SAMPLE_DIRECT, JUNE)
        assert answer.status is PriceStatus.UNKNOWN
        assert "2026-09-01" in answer.reason

    def test_a_model_without_a_price_is_unknown_and_never_zero(self, book: Pricing) -> None:
        answer = book.price(SAMPLE_UNPRICED, SAMPLE_DIRECT, NOW)
        assert answer.status is PriceStatus.UNKNOWN
        assert answer.price is None
        assert answer.reason and answer.next_step
        with pytest.raises(PricingError) as refused:
            answer.require()
        assert refused.value.code == "pricing.price_unknown"

    def test_blended_with_an_unknown_price_gives_no_number(self, book: Pricing) -> None:
        answer, blended = book.blended(SAMPLE_UNPRICED, SAMPLE_DIRECT, NOW, MIX)
        assert not answer.known
        assert blended is None

    def test_blended_80_20(self, book: Pricing) -> None:
        _, blended = book.blended(SAMPLE_LARGE, SAMPLE_DIRECT, NOW, MIX)
        assert blended is not None
        assert blended.exact_micros == Fraction(7_200_000)
        assert blended.per_million == Money(7_200_000, "USD")

    def test_another_currency_is_said_and_not_converted(self, book: Pricing) -> None:
        answer = book.price(SAMPLE_EURO, SAMPLE_DIRECT, NOW, currency="USD")
        assert answer.status is PriceStatus.OTHER_CURRENCY
        assert answer.price is None
        assert "EUR" in answer.reason and "USD" in answer.reason
        assert book.price(SAMPLE_EURO, SAMPLE_DIRECT, NOW, currency="EUR").known

    def test_an_old_price_is_marked(self, book: Pricing) -> None:
        assert book.price(SAMPLE_OLD, SAMPLE_DIRECT, NOW).needs_check
        assert not book.price(SAMPLE_LARGE, SAMPLE_DIRECT, NOW).needs_check

    def test_long_prompts_use_their_own_rate(self, book: Pricing) -> None:
        price = book.price(SAMPLE_SMALL, SAMPLE_DIRECT, NOW).require()
        assert price.rates_for(100_000).input_micros == 100_000
        assert price.rates_for(100_001).input_micros == 500_000

    def test_a_gpu_is_priced_by_the_hour(self, book: Pricing) -> None:
        answer = book.gpu_price(SAMPLE_GPU, SAMPLE_OWN_GPU, NOW)
        assert answer.require().hourly == Money(4_000_000, "USD")
        assert not book.gpu_price("sample-other-gpu", SAMPLE_OWN_GPU, NOW).known

    def test_every_way_of_buying_in_a_fixed_order(self, book: Pricing) -> None:
        paths = [str(price.path) for price in book.paths(SAMPLE_OPEN, NOW)]
        assert paths == sorted([SAMPLE_DIRECT, SAMPLE_REGION])
        assert book.paths(SAMPLE_UNPRICED, NOW) == ()

    def test_a_price_opens_by_its_id(self, book: Pricing) -> None:
        old = book.price(SAMPLE_LARGE, SAMPLE_DIRECT, OCTOBER).require()
        assert book.get(old.id) == old
        assert book.get("no-such-price") is None

    def test_a_time_needs_a_time_zone(self, book: Pricing) -> None:
        with pytest.raises(PricingError) as refused:
            book.price(SAMPLE_LARGE, SAMPLE_DIRECT, datetime(2026, 12, 25))
        assert refused.value.code == "pricing.time_without_zone"

    def test_an_unknown_way_of_buying_is_refused(self, book: Pricing) -> None:
        with pytest.raises(PricingError) as refused:
            book.price(SAMPLE_LARGE, "from a friend", NOW)
        assert refused.value.code == "pricing.path_invalid"

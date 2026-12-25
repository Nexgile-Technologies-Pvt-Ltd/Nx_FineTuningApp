from __future__ import annotations

import pytest

from nx_engine.contracts.pricing import Pricing
from nx_engine.fakes.pricing import SAMPLE_GPU_PRICES, SAMPLE_TOKEN_PRICES, FakePricing
from nx_engine.modules.pricing.tests.contract_suite import PricingContractSuite


class TestFakePricing(PricingContractSuite):
    @pytest.fixture
    def book(self) -> Pricing:
        return FakePricing()

    def test_the_prices_are_marked_as_made_up(self, book: Pricing) -> None:
        assert book.is_sample_data
        for price in (*SAMPLE_TOKEN_PRICES, *SAMPLE_GPU_PRICES):
            assert "made-up" in (price.source_url or "")
            assert "Made-up" in price.source_note

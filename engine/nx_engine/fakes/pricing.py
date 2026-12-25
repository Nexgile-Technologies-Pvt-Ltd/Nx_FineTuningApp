"""A stand-in for the ``pricing`` module, with made-up prices.

Every model, GPU and price here is invented. Use it to build and test your module before the real
price book is there:

    from nx_engine.fakes.pricing import FakePricing, SAMPLE_LARGE, SAMPLE_DIRECT

    answer = FakePricing().price(SAMPLE_LARGE, SAMPLE_DIRECT, at)
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime

from nx_engine.contracts.pricing import (
    Blended,
    GpuPrice,
    PriceAnswer,
    PurchasePath,
    TokenMix,
    TokenPrice,
    TokenRates,
    blend,
    day_of,
    pick_price,
)

IS_FAKE = True

SAMPLE_LARGE = "sample-large"  # $4.00 in, $20.00 out, with a price change on 1 December 2026
SAMPLE_SMALL = "sample-small"  # cheap, and dearer for prompts over 100,000 tokens
SAMPLE_OPEN = "sample-open"  # two ways of buying
SAMPLE_EURO = "sample-euro"  # priced in EUR
SAMPLE_OLD = "sample-old"  # read long ago, so it is marked "check this price"
SAMPLE_UNPRICED = "sample-unpriced"  # known to nobody: the answer is "unknown"
SAMPLE_GPU = "sample-gpu"  # $4.00 an hour

SAMPLE_DIRECT = "direct:sample-provider"
SAMPLE_REGION = "cloud_region:sample-cloud:eu-1"
SAMPLE_OWN_GPU = "own_gpu:sample-datacentre"

_SOURCE = "https://example.com/made-up-prices"
_NOTE = "Made-up sample price"


def _token(
    number: int,
    model: str,
    path: str,
    rates: tuple[TokenRates, ...],
    starts_on: date,
    read_on: date | None = None,
    currency: str = "USD",
) -> TokenPrice:
    return TokenPrice(
        id=f"01900000-0000-7000-8000-0000000006{number:02d}",
        path=PurchasePath.parse(path),
        currency=currency,
        starts_on=starts_on,
        read_on=read_on or starts_on,
        source_url=_SOURCE,
        source_note=_NOTE,
        model=model,
        rates=rates,
    )


_AUTUMN = date(2026, 9, 1)
_DECEMBER = date(2026, 12, 1)

SAMPLE_TOKEN_PRICES: tuple[TokenPrice, ...] = (
    _token(1, SAMPLE_LARGE, SAMPLE_DIRECT, (TokenRates(5_000_000, 25_000_000),), _AUTUMN),
    _token(
        2,
        SAMPLE_LARGE,
        SAMPLE_DIRECT,
        (TokenRates(4_000_000, 20_000_000, 400_000, 5_000_000),),
        _DECEMBER,
    ),
    _token(
        3,
        SAMPLE_SMALL,
        SAMPLE_DIRECT,
        (
            TokenRates(100_000, 500_000, 10_000),
            TokenRates(500_000, 2_500_000, 50_000, over_input_tokens=100_000),
        ),
        _DECEMBER,
    ),
    _token(4, SAMPLE_OPEN, SAMPLE_DIRECT, (TokenRates(150_000, 600_000),), _DECEMBER),
    _token(5, SAMPLE_OPEN, SAMPLE_REGION, (TokenRates(200_000, 700_000),), _DECEMBER),
    _token(
        6,
        SAMPLE_EURO,
        SAMPLE_DIRECT,
        (TokenRates(1_000_000, 3_000_000),),
        _DECEMBER,
        currency="EUR",
    ),
    _token(7, SAMPLE_OLD, SAMPLE_DIRECT, (TokenRates(900_000, 900_000),), date(2026, 1, 1)),
)

SAMPLE_GPU_PRICES: tuple[GpuPrice, ...] = (
    GpuPrice(
        id="01900000-0000-7000-8000-000000000651",
        path=PurchasePath.parse(SAMPLE_OWN_GPU),
        currency="USD",
        starts_on=_DECEMBER,
        read_on=_DECEMBER,
        source_url=_SOURCE,
        source_note=_NOTE,
        gpu=SAMPLE_GPU,
        hourly_micros=4_000_000,
    ),
)

SAMPLE_NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)


class FakePricing:
    """Made-up prices behind the real calculation. The clock stands still, so tests repeat."""

    is_sample_data = True

    def __init__(
        self,
        token_prices: Iterable[TokenPrice] = SAMPLE_TOKEN_PRICES,
        gpu_prices: Iterable[GpuPrice] = SAMPLE_GPU_PRICES,
        now: Callable[[], datetime] = lambda: SAMPLE_NOW,
    ) -> None:
        self._token_prices = tuple(token_prices)
        self._gpu_prices = tuple(gpu_prices)
        self._now = now

    def price(
        self, model: str, path: str | PurchasePath, at: datetime, currency: str | None = None
    ) -> PriceAnswer[TokenPrice]:
        way = PurchasePath.parse(path)
        found = [p for p in self._token_prices if p.model == model and p.path == way]
        return pick_price(found, f"{model} by {way}", at, day_of(self._now()), currency)

    def gpu_price(
        self, gpu: str, path: str | PurchasePath, at: datetime, currency: str | None = None
    ) -> PriceAnswer[GpuPrice]:
        way = PurchasePath.parse(path)
        found = [p for p in self._gpu_prices if p.gpu == gpu and p.path == way]
        return pick_price(found, f"{gpu} by {way}", at, day_of(self._now()), currency)

    def blended(
        self,
        model: str,
        path: str | PurchasePath,
        at: datetime,
        mix: TokenMix,
        currency: str | None = None,
    ) -> tuple[PriceAnswer[TokenPrice], Blended | None]:
        answer = self.price(model, path, at, currency)
        return answer, blend(answer.price, mix) if answer.price else None

    def paths(self, model: str, at: datetime) -> tuple[TokenPrice, ...]:
        ways = sorted({str(price.path) for price in self._token_prices if price.model == model})
        answers = (self.price(model, way, at) for way in ways)
        return tuple(answer.price for answer in answers if answer.price)

    def get(self, price_id: str) -> TokenPrice | GpuPrice | None:
        every: tuple[TokenPrice | GpuPrice, ...] = (*self._token_prices, *self._gpu_prices)
        return next((price for price in every if price.id == price_id), None)

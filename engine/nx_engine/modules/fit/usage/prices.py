"""Work out a spend that the file does not give, and say what it rests on."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from enum import StrEnum

from nx_engine.contracts.pricing import Money, Pricing, TokenPrice, TokenUsage, token_cost


class UsageSpendBasis(StrEnum):
    FILE = "file"  # the file says it
    CALCULATED = "calculated"  # tokens × the list price of that day
    ESTIMATED = "estimated"  # the same with something assumed
    UNKNOWN = "unknown"


class UsageSpendWhy(StrEnum):
    NONE = ""
    TODAYS_PRICE = "todays_price"  # no price is known for that day
    ASSUMED_OUTPUT = "assumed_output"
    NO_MODEL = "no_model"
    NO_INPUT = "no_input"
    NO_OUTPUT = "no_output"
    NO_PRICE = "no_price"
    SEVERAL_PRICES = "several_prices"  # more than one way of buying


@dataclass(frozen=True, slots=True)
class Spend:
    basis: UsageSpendBasis
    why: UsageSpendWhy = UsageSpendWhy.NONE
    amount: Money | None = None
    price_id: str | None = None


_SNAPSHOT = re.compile(r"[-@](?:\d{8}|\d{4}-\d{2}-\d{2})$")


def plain_name(model: str) -> str:
    """``Claude-Opus-5-6-20261101`` is the snapshot of a day. Its price is that of the model."""
    return _SNAPSHOT.sub("", model.strip().lower())


class PriceFinder:
    """Remembers what it found, because a file names the same few models again and again."""

    def __init__(
        self, pricing: Pricing, chosen: Mapping[str, tuple[str, str]], now: datetime
    ) -> None:
        self._pricing = pricing
        self._chosen = chosen
        self._now = now
        self._ways: dict[str, tuple[str, str] | UsageSpendWhy] = {}
        self._found: dict[tuple[str, date], tuple[TokenPrice | None, UsageSpendWhy]] = {}

    def spend(
        self,
        *,
        model: str,
        day: date,
        requests: int,
        input_tokens: int | None,
        output_tokens: int | None,
        output_assumed: bool,
        cached: int,
        cache_write: int,
    ) -> Spend:
        if input_tokens is None:
            return Spend(UsageSpendBasis.UNKNOWN, UsageSpendWhy.NO_INPUT)
        if output_tokens is None:
            return Spend(UsageSpendBasis.UNKNOWN, UsageSpendWhy.NO_OUTPUT)
        price, why = self.price(model, day)
        if price is None:
            return Spend(UsageSpendBasis.UNKNOWN, why)
        usage = TokenUsage(input_tokens, output_tokens, cached, cache_write, max(requests, 1))
        if why is UsageSpendWhy.NONE and output_assumed:
            why = UsageSpendWhy.ASSUMED_OUTPUT
        basis = (
            UsageSpendBasis.CALCULATED if why is UsageSpendWhy.NONE else UsageSpendBasis.ESTIMATED
        )
        return Spend(basis, why, token_cost(price, usage).amount, price.id)

    def longest_rate(self, model: str, day: date, average: int) -> int:
        """Where the rate for a prompt of this length begins. Long prompts can cost more."""
        price, _ = self.price(model, day)
        return price.rates_for(average).over_input_tokens if price is not None else 0

    def price(self, model: str, day: date) -> tuple[TokenPrice | None, UsageSpendWhy]:
        key = (model, day)
        if key not in self._found:
            self._found[key] = self._look_up(model, day)
        return self._found[key]

    def _look_up(self, model: str, day: date) -> tuple[TokenPrice | None, UsageSpendWhy]:
        way = self._way(model)
        if isinstance(way, UsageSpendWhy):
            return None, way
        item, path = way
        that_day = self._pricing.price(item, path, datetime.combine(day, time(12), UTC))
        if that_day.price is not None:
            return that_day.price, UsageSpendWhy.NONE
        today = self._pricing.price(item, path, self._now)
        if today.price is not None:
            return today.price, UsageSpendWhy.TODAYS_PRICE
        return None, UsageSpendWhy.NO_PRICE

    def _way(self, model: str) -> tuple[str, str] | UsageSpendWhy:
        if not model:
            return UsageSpendWhy.NO_MODEL
        if model in self._chosen:
            return self._chosen[model]
        if model not in self._ways:
            self._ways[model] = UsageSpendWhy.NO_PRICE
            for name in dict.fromkeys((model, plain_name(model))):
                paths = self._pricing.paths(name, self._now)
                if len(paths) == 1:
                    self._ways[model] = (name, str(paths[0].path))
                    break
                if paths:
                    self._ways[model] = UsageSpendWhy.SEVERAL_PRICES
                    break
        return self._ways[model]

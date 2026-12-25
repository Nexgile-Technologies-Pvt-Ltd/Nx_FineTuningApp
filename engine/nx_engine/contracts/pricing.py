"""What the ``pricing`` module offers the other modules.

Owner: dev6. Import from here only, never from ``nx_engine.modules.pricing``.

Three rules hold everywhere in this file:

* Money is whole numbers with a currency code, never floating point.
* An unknown price is ``unknown``. It is never zero and never a guess.
* Nothing converts one currency into another.

The formulas live here too, so that the fit check, the ledger, the router and the
stand-in all calculate in exactly the same way.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from fractions import Fraction
from typing import Protocol, runtime_checkable

from nx_engine.core.errors import InvalidError

MICROS_PER_UNIT = 1_000_000
PICOS_PER_MICRO = 1_000_000
TOKENS_PER_MILLION = 1_000_000
SECONDS_PER_HOUR = 3_600

#: A price that nobody has read again for longer than this is marked "check this price" (proposed).
CHECK_PRICE_AFTER_DAYS = 90

#: Topic on ``core.events``, after a price was added, replaced or withdrawn.
PRICES_CHANGED = "pricing.prices_changed"  # data: price_id, replaces

_CURRENCY = re.compile(r"[A-Z]{3}")
_PATH_PART = re.compile(r"[a-z0-9][a-z0-9._-]*")


class PricingError(InvalidError):
    """A refusal a person can act on: a stable code, a plain sentence and a next step."""

    title = "This price cannot be used"

    def __init__(self, code: str, detail: str, next_step: str, *, status: int = 422) -> None:
        super().__init__(detail, next_step=next_step, code=f"pricing.{code}")
        self.status = status


# --------------------------------------------------------------------------- money


def round_half_even(value: Fraction) -> int:
    """Round to the nearest whole number. Halves go to the even neighbour."""
    return round(value)


@dataclass(frozen=True, slots=True)
class Money:
    """An amount in whole micro-units (millionths of the currency).

    One cheap token can cost less than one micro-unit, so ``picos`` holds the rest: millionths of
    a micro-unit, always from 0 to 999,999. Prices and limits have ``picos == 0``. The ledger keeps
    ``picos``, so that many tiny amounts add up exactly. Round only when a total is shown.
    """

    micros: int
    currency: str
    picos: int = 0

    def __post_init__(self) -> None:
        for name, value in (("micros", self.micros), ("picos", self.picos)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be a whole number, not {type(value).__name__}")
        if not 0 <= self.picos < PICOS_PER_MICRO:
            raise ValueError("picos must be from 0 to 999,999")
        if not isinstance(self.currency, str) or not _CURRENCY.fullmatch(self.currency):
            raise PricingError(
                "currency_invalid",
                f"“{self.currency}” is not a currency code.",
                "Use the three-letter code, such as USD or EUR.",
            )

    @classmethod
    def zero(cls, currency: str) -> Money:
        return cls(0, currency)

    @classmethod
    def from_picos(cls, total_picos: int, currency: str) -> Money:
        micros, picos = divmod(total_picos, PICOS_PER_MICRO)
        return cls(micros, currency, picos)

    @classmethod
    def from_decimal(cls, amount: Decimal | str | int, currency: str) -> Money:
        """Read ``"4.29"`` as 4,290,000 micro-units. Refuses more than six decimal places."""
        return cls(decimal_to_micros(amount), currency)

    @property
    def total_picos(self) -> int:
        return self.micros * PICOS_PER_MICRO + self.picos

    def to_decimal(self) -> Decimal:
        """The exact amount in units of the currency."""
        return _exact_decimal(self.total_picos, 12)

    def rounded(self) -> Money:
        """The amount in whole micro-units. Only for showing a result."""
        return Money(round_half_even(Fraction(self.total_picos, PICOS_PER_MICRO)), self.currency)

    def show(self) -> str:
        """The amount for a sentence, such as ``1,234.50 USD``. Tiny amounts keep six places."""
        micros = self.rounded().micros
        places = 2 if micros % 10_000 == 0 or abs(micros) >= 10_000 else 6
        shown = round_half_even(Fraction(micros * 10**places, MICROS_PER_UNIT))
        if micros == 0 and self.total_picos != 0:
            return f"less than 0.000001 {self.currency}"
        return f"{Decimal(shown).scaleb(-places):,.{places}f} {self.currency}"

    def __add__(self, other: Money) -> Money:
        self._same_currency(other)
        return Money.from_picos(self.total_picos + other.total_picos, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._same_currency(other)
        return Money.from_picos(self.total_picos - other.total_picos, self.currency)

    def __neg__(self) -> Money:
        return Money.from_picos(-self.total_picos, self.currency)

    def __lt__(self, other: Money) -> bool:
        self._same_currency(other)
        return self.total_picos < other.total_picos

    def __le__(self, other: Money) -> bool:
        self._same_currency(other)
        return self.total_picos <= other.total_picos

    def __gt__(self, other: Money) -> bool:
        return other < self

    def __ge__(self, other: Money) -> bool:
        return other <= self

    def _same_currency(self, other: Money) -> None:
        if not isinstance(other, Money):
            raise TypeError("money can only be combined with money")
        if self.currency != other.currency:
            raise PricingError(
                "currency_mismatch",
                f"{self.currency} and {other.currency} cannot be added or compared.",
                "Keep the two amounts apart. The app never converts a currency by itself.",
            )

    def __str__(self) -> str:
        return f"{self.to_decimal():f} {self.currency}"


def _exact_decimal(whole: int, places: int) -> Decimal:
    """``whole / 10**places`` as a decimal, without the limits of the decimal context."""
    sign = 1 if whole < 0 else 0
    digits = tuple(int(digit) for digit in str(abs(whole)))
    value = Decimal((sign, digits, -places))
    text = f"{value:f}".rstrip("0").rstrip(".") if places else str(whole)
    return Decimal(text or "0")


def decimal_to_micros(amount: Decimal | str | int) -> int:
    """Turn an amount written with a decimal point into whole micro-units, exactly."""
    if isinstance(amount, (float, bool)):
        raise TypeError("money is never a floating point number: pass a string or a Decimal")
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount).strip())
    except InvalidOperation as error:
        raise PricingError(
            "amount_invalid", f"“{amount}” is not an amount.", "Write it like 4.29."
        ) from error
    if not value.is_finite():
        raise PricingError("amount_invalid", f"“{amount}” is not an amount.", "Write it like 4.29.")
    micros = Fraction(value) * MICROS_PER_UNIT
    if micros.denominator != 1:
        raise PricingError(
            "amount_too_fine",
            f"{amount} has more than six decimal places, and the app stores six.",
            "Round it to six decimal places, and say so in the note.",
        )
    return micros.numerator


# --------------------------------------------------------------------------- ways of buying


class PathKind(StrEnum):
    """The four ways to buy a model (RTR-8)."""

    DIRECT = "direct"  # contract with the company that offers the model
    MARKETPLACE = "marketplace"  # bought through a cloud marketplace
    CLOUD_REGION = "cloud_region"  # served by a cloud provider in a named region
    OWN_GPU = "own_gpu"  # own or rented GPUs, paid by the hour


@dataclass(frozen=True, slots=True)
class PurchasePath:
    """One way of buying, written as ``kind:provider`` or ``kind:provider:region``.

    Examples: ``direct:anthropic``, ``cloud_region:aws-bedrock:eu-central-1``, ``own_gpu:modal``.
    """

    kind: PathKind
    provider: str
    region: str | None = None

    def __post_init__(self) -> None:
        for part in (self.provider, self.region):
            if part is not None and not _PATH_PART.fullmatch(part):
                raise _bad_path(f"{self.kind}:{self.provider}")
        if self.kind is PathKind.CLOUD_REGION and self.region is None:
            raise PricingError(
                "path_needs_region",
                f"“{self.kind}:{self.provider}” does not say which region it is in.",
                "Add the region, for example cloud_region:aws-bedrock:eu-central-1.",
            )

    @classmethod
    def parse(cls, text: str | PurchasePath) -> PurchasePath:
        if isinstance(text, PurchasePath):
            return text
        parts = text.split(":")
        if len(parts) not in (2, 3) or parts[0] not in tuple(PathKind):
            raise _bad_path(text)
        return cls(PathKind(parts[0]), parts[1], parts[2] if len(parts) == 3 else None)

    def __str__(self) -> str:
        return ":".join(part for part in (self.kind.value, self.provider, self.region) if part)


def _bad_path(text: str) -> PricingError:
    return PricingError(
        "path_invalid",
        f"“{text}” is not a way of buying that the app knows.",
        "Write kind:provider or kind:provider:region, where kind is direct, marketplace, "
        "cloud_region or own_gpu.",
    )


# --------------------------------------------------------------------------- prices


@dataclass(frozen=True, slots=True)
class TokenRates:
    """Rates in micro-units for 1M tokens, for prompts longer than ``over_input_tokens``."""

    input_micros: int
    output_micros: int
    cached_input_micros: int | None = None  # reading from the prompt cache
    cache_write_micros: int | None = None  # writing to the prompt cache
    over_input_tokens: int = 0

    def __post_init__(self) -> None:
        for name in ("input_micros", "output_micros", "cached_input_micros", "cache_write_micros"):
            value = getattr(self, name)
            if value is None and name.startswith("cache"):
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be a whole number of micro-units")
            if value < 0:
                raise PricingError(
                    "price_negative", "A price cannot be below zero.", "Enter zero or more."
                )
        if self.over_input_tokens < 0:
            raise PricingError(
                "tier_invalid",
                "The prompt length where a rate starts cannot be below zero.",
                "Enter 0 for the ordinary rate.",
            )


@dataclass(frozen=True, slots=True, kw_only=True)
class PriceRecord:
    """What every price carries: where it comes from, from when it counts and who read it when."""

    id: str
    path: PurchasePath
    currency: str
    starts_on: date  # from 00:00 UTC on this day
    read_on: date  # the last day somebody compared it with its source
    source_url: str | None  # a link, or None for a private contract named in source_note
    source_note: str = ""
    built_in: bool = False
    replaces: str | None = None  # the price this one corrects


@dataclass(frozen=True, slots=True, kw_only=True)
class TokenPrice(PriceRecord):
    """The price of one model by one way of buying."""

    model: str
    rates: tuple[TokenRates, ...]  # ordinary rate first, then the rates for longer prompts

    def __post_init__(self) -> None:
        starts = [rate.over_input_tokens for rate in self.rates]
        if not starts or starts[0] != 0 or starts != sorted(set(starts)):
            raise PricingError(
                "tier_invalid",
                "The rates must begin at a prompt length of 0, and no length may appear twice.",
                "Add the ordinary rate first, then one rate for each longer prompt length.",
            )
        if self.path.kind is PathKind.OWN_GPU:
            raise PricingError(
                "own_gpu_needs_hours",
                "Own GPUs are paid by the hour, so they have no token price of their own.",
                "Enter the hourly price of the GPU. The app works out the price for 1M tokens.",
            )

    def rates_for(self, input_tokens: int | None) -> TokenRates:
        """The rates for a prompt of this length. ``None`` gives the ordinary rate."""
        chosen = self.rates[0]
        for rate in self.rates[1:]:
            if input_tokens is not None and input_tokens > rate.over_input_tokens:
                chosen = rate
        return chosen


@dataclass(frozen=True, slots=True, kw_only=True)
class GpuPrice(PriceRecord):
    """The price of one GPU for one hour."""

    gpu: str
    hourly_micros: int

    def __post_init__(self) -> None:
        if isinstance(self.hourly_micros, bool) or not isinstance(self.hourly_micros, int):
            raise TypeError("hourly_micros must be a whole number of micro-units")
        if self.hourly_micros < 0:
            raise PricingError(
                "price_negative", "A price cannot be below zero.", "Enter zero or more."
            )
        if self.path.kind is not PathKind.OWN_GPU:
            raise PricingError(
                "path_invalid",
                f"An hourly GPU price belongs to own GPUs, not to “{self.path}”.",
                "Use a path that starts with own_gpu.",
            )

    @property
    def hourly(self) -> Money:
        return Money(self.hourly_micros, self.currency)


def price_needs_check(price: PriceRecord, today: date) -> bool:
    """True when nobody compared the price with its source for more than 90 days (proposed)."""
    return (today - price.read_on).days > CHECK_PRICE_AFTER_DAYS


class PriceStatus(StrEnum):
    KNOWN = "known"
    UNKNOWN = "unknown"
    OTHER_CURRENCY = "other_currency"  # a price exists, but not in the currency asked for
    NEEDS_CHOICE = "needs_choice"  # two prices start on the same day


@dataclass(frozen=True, slots=True)
class PriceAnswer[P: PriceRecord]:
    """The answer to "what does this cost?". Read ``status`` before ``price``.

    ``price`` is only filled when the status is ``known``. For every other status, ``reason`` and
    ``next_step`` say in plain words what is missing, and ``candidates`` lists what was found.
    """

    status: PriceStatus
    price: P | None = None
    reason: str = ""
    next_step: str = ""
    needs_check: bool = False  # show "check this price"
    candidates: tuple[P, ...] = ()

    @property
    def known(self) -> bool:
        return self.status is PriceStatus.KNOWN

    def require(self) -> P:
        """The price, or a refusal. Use it where work cannot go on without a price."""
        if self.price is None:
            raise PricingError(f"price_{self.status}", self.reason, self.next_step)
        return self.price


# --------------------------------------------------------------------------- blended price (FIT-4)


def _share(name: str, value: Decimal | str | int) -> Decimal:
    if isinstance(value, (float, bool)):
        raise TypeError(f"{name} must be a Decimal or a string, not a floating point number")
    try:
        share = Decimal(str(value).strip())
    except InvalidOperation as error:
        raise PricingError(
            "share_invalid", f"“{value}” is not a share.", "Write 80% as 0.8."
        ) from error
    if not share.is_finite() or not 0 <= share <= 1:
        raise PricingError(
            "share_invalid",
            f"A share must be from 0% to 100%, and this one is {value}.",
            "Write 80% as 0.8.",
        )
    return share


def percent(share: Decimal | Fraction) -> str:
    """Write a share as a percentage, such as ``80%`` or ``33.3%``."""
    ten_thousandths = round_half_even(Fraction(share) * 1_000_000)
    return f"{_exact_decimal(ten_thousandths, 4):f}%"


@dataclass(frozen=True, slots=True)
class TokenMix:
    """How a task splits its tokens. The two shares must add up to exactly 100%."""

    input_share: Decimal
    output_share: Decimal
    cached_share_of_input: Decimal = Decimal(0)
    typical_input_tokens: int | None = None  # prompt length, for prices that rise with it

    def __init__(
        self,
        input_share: Decimal | str | int,
        output_share: Decimal | str | int,
        cached_share_of_input: Decimal | str | int = 0,
        typical_input_tokens: int | None = None,
    ) -> None:
        inputs = _share("input_share", input_share)
        outputs = _share("output_share", output_share)
        cached = _share("cached_share_of_input", cached_share_of_input)
        total = Fraction(inputs) + Fraction(outputs)
        if total != 1:
            raise PricingError(
                "shares_not_100",
                f"The input and output shares add up to {percent(total)}, not 100%.",
                "Change one of them so that the sum is 100%.",
            )
        if typical_input_tokens is not None and typical_input_tokens < 0:
            raise PricingError(
                "tokens_negative", "A prompt cannot have fewer than 0 tokens.", "Enter 0 or more."
            )
        object.__setattr__(self, "input_share", inputs)
        object.__setattr__(self, "output_share", outputs)
        object.__setattr__(self, "cached_share_of_input", cached)
        object.__setattr__(self, "typical_input_tokens", typical_input_tokens)


@dataclass(frozen=True, slots=True)
class Blended:
    """A blended price for 1M tokens, with what went into it."""

    exact_micros: Fraction  # use this to calculate further
    currency: str
    mix: TokenMix
    rates: TokenRates
    price_id: str
    used: tuple[str, ...]  # which rates the calculation used, in plain words

    @property
    def per_million(self) -> Money:
        """The price for 1M tokens, rounded to a whole micro-unit for showing."""
        return Money(round_half_even(self.exact_micros), self.currency)


def blend(price: TokenPrice, mix: TokenMix) -> Blended:
    """FIT-4: input share × input rate + output share × output rate."""
    rates = price.rates_for(mix.typical_input_tokens)
    used = [_tier_sentence(price, rates, mix.typical_input_tokens)]
    cached = Fraction(mix.cached_share_of_input)
    cached_rate = rates.input_micros
    if cached:
        if rates.cached_input_micros is None:
            used.append(
                "No price for cached input was entered, so cached input counts at the full rate."
            )
        else:
            cached_rate = rates.cached_input_micros
            used.append(f"The cached rate for {percent(mix.cached_share_of_input)} of the input.")
    input_rate = (1 - cached) * rates.input_micros + cached * cached_rate
    exact = (
        Fraction(mix.input_share) * input_rate + Fraction(mix.output_share) * rates.output_micros
    )
    return Blended(exact, price.currency, mix, rates, price.id, tuple(used))


def _tier_sentence(price: TokenPrice, rates: TokenRates, input_tokens: int | None) -> str:
    if rates.over_input_tokens:
        return f"The rate for prompts over {rates.over_input_tokens:,} tokens."
    if len(price.rates) == 1:
        return "The ordinary rate."
    limit = price.rates[1].over_input_tokens
    if input_tokens is None:
        return (
            f"The ordinary rate. Prompts over {limit:,} tokens cost more, "
            "and no prompt length was given."
        )
    return f"The ordinary rate, for prompts up to {limit:,} tokens."


# --------------------------------------------------------------------------- cost of real use


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Tokens used by one request, or by several requests added together.

    ``input_tokens`` counts all input, cached or not. Some services report cached input apart from
    the rest: add it before you fill this in. ``None`` means that the service did not say.
    """

    input_tokens: int
    output_tokens: int
    cached_input_tokens: int | None = None
    cache_write_tokens: int | None = None
    requests: int = 1

    def __post_init__(self) -> None:
        for name in ("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_tokens"):
            value = getattr(self, name)
            if value is None and name.startswith("cache"):
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be a whole number")
            if value < 0:
                raise PricingError(
                    "tokens_negative", "A token count cannot be below zero.", "Enter 0 or more."
                )
        if self.requests < 1:
            raise PricingError(
                "requests_invalid", "Usage needs at least one request.", "Enter 1 or more."
            )
        if (self.cached_input_tokens or 0) + (self.cache_write_tokens or 0) > self.input_tokens:
            raise PricingError(
                "cached_more_than_input",
                "More input tokens are marked as cached than there are input tokens.",
                "Count cached tokens as part of the input tokens.",
            )


@dataclass(frozen=True, slots=True)
class GpuUsage:
    """Time on GPUs. Two GPUs for one hour are ``GpuUsage(2, 3600)``."""

    gpu_count: int
    seconds: int

    def __post_init__(self) -> None:
        if self.gpu_count < 1 or self.seconds < 0:
            raise PricingError(
                "gpu_usage_invalid",
                "GPU use needs at least one GPU and a time that is not negative.",
                "Correct the number of GPUs or the time.",
            )

    @property
    def gpu_seconds(self) -> int:
        return self.gpu_count * self.seconds


@dataclass(frozen=True, slots=True)
class CostLine:
    """One part of a cost, such as "Output tokens"."""

    label: str
    quantity: int
    unit: str  # "tokens" or "GPU seconds"
    rate_micros: int  # for 1M tokens, or for one GPU hour
    amount: Money


@dataclass(frozen=True, slots=True)
class CostCalculation:
    """What a use costs, with every part of the sum and the price behind it."""

    amount: Money
    price_id: str
    lines: tuple[CostLine, ...]
    used: tuple[str, ...]  # which rates the calculation used, in plain words


def token_cost(price: TokenPrice, usage: TokenUsage) -> CostCalculation:
    """The exact cost of a use. Nothing is rounded."""
    average = -(-usage.input_tokens // usage.requests)
    rates = price.rates_for(average)
    used = [_tier_sentence(price, rates, average)]
    if len(price.rates) > 1 and usage.requests > 1:
        used.append(f"The average prompt length of {usage.requests:,} requests chose the rate.")
    cached = usage.cached_input_tokens or 0
    written = usage.cache_write_tokens or 0
    parts = [("Input tokens", usage.input_tokens - cached - written, rates.input_micros)]
    for label, tokens, rate in (
        ("Cached input tokens", cached, rates.cached_input_micros),
        ("Input tokens written to the cache", written, rates.cache_write_micros),
    ):
        if not tokens:
            continue
        if rate is None:
            used.append(f"{label}: no price was entered, so they count at the full input rate.")
            rate = rates.input_micros
        parts.append((label, tokens, rate))
    parts.append(("Output tokens", usage.output_tokens, rates.output_micros))
    # tokens × micro-units per 1M tokens is a whole number of millionths of a micro-unit
    lines = tuple(
        CostLine(label, tokens, "tokens", rate, Money.from_picos(tokens * rate, price.currency))
        for label, tokens, rate in parts
    )
    return CostCalculation(add_money(price.currency, lines), price.id, lines, tuple(used))


def gpu_cost(price: GpuPrice, usage: GpuUsage) -> CostCalculation:
    """GPU time × hourly price, exact to a millionth of a micro-unit."""
    picos = round_half_even(
        Fraction(usage.gpu_seconds * price.hourly_micros * PICOS_PER_MICRO, SECONDS_PER_HOUR)
    )
    amount = Money.from_picos(picos, price.currency)
    line = CostLine("GPU time", usage.gpu_seconds, "GPU seconds", price.hourly_micros, amount)
    return CostCalculation(amount, price.id, (line,), ("The hourly price of the GPU.",))


def add_money(currency: str, lines: Iterable[CostLine]) -> Money:
    return Money.from_picos(sum(line.amount.total_picos for line in lines), currency)


@dataclass(frozen=True, slots=True)
class OwnGpuRate:
    """The price for 1M tokens on own GPUs, always with the assumptions behind it (RTR-8)."""

    exact_micros: Fraction
    currency: str
    price_id: str
    gpu_count: int
    hours: Decimal
    tokens: int

    @property
    def per_million(self) -> Money:
        return Money(round_half_even(self.exact_micros), self.currency)

    @property
    def assumptions(self) -> str:
        gpus = "1 GPU" if self.gpu_count == 1 else f"{self.gpu_count} GPUs"
        return f"{gpus} for {self.hours:,} hours, for {self.tokens:,} tokens."


def own_gpu_rate(
    price: GpuPrice, gpu_count: int, hours: Decimal | str | int, tokens: int
) -> OwnGpuRate:
    """Turn an hourly price into a price for 1M tokens, from paid hours and tokens processed.

    ``hours`` are the hours you pay for, idle time included.
    """
    if isinstance(hours, float):
        raise TypeError("hours must be a Decimal or a string, not a floating point number")
    paid = Decimal(str(hours))
    if gpu_count < 1 or paid <= 0:
        raise PricingError(
            "gpu_usage_invalid",
            "GPU use needs at least one GPU and more than 0 hours.",
            "Correct the number of GPUs or the hours.",
        )
    if tokens <= 0:
        raise PricingError(
            "tokens_missing",
            "Without processed tokens there is no price for 1M tokens. The GPUs only cost money.",
            "Enter the tokens these GPUs process in that time.",
        )
    exact = Fraction(paid) * gpu_count * price.hourly_micros * Fraction(TOKENS_PER_MILLION, tokens)
    return OwnGpuRate(exact, price.currency, price.id, gpu_count, paid, tokens)


# --------------------------------------------------------------------------- interface


@runtime_checkable
class Pricing(Protocol):
    """The price book. ``at`` is a time with a time zone, and ``path`` is a way of buying."""

    @property
    def is_sample_data(self) -> bool:
        """True for the stand-in, whose prices are made up."""
        ...

    def price(
        self, model: str, path: str | PurchasePath, at: datetime, currency: str | None = None
    ) -> PriceAnswer[TokenPrice]:
        """The token price that counted at that time.

        With ``currency``, a price in another currency gives ``other_currency``, never a conversion.
        """
        ...

    def gpu_price(
        self, gpu: str, path: str | PurchasePath, at: datetime, currency: str | None = None
    ) -> PriceAnswer[GpuPrice]:
        """The hourly price of a GPU that counted at that time."""
        ...

    def blended(
        self,
        model: str,
        path: str | PurchasePath,
        at: datetime,
        mix: TokenMix,
        currency: str | None = None,
    ) -> tuple[PriceAnswer[TokenPrice], Blended | None]:
        """The blended price (FIT-4), or ``None`` beside the answer that says why not."""
        ...

    def paths(self, model: str, at: datetime) -> tuple[TokenPrice, ...]:
        """Every way of buying this model that has a price at that time, in a fixed order."""
        ...

    def get(self, price_id: str) -> TokenPrice | GpuPrice | None:
        """One price by its ID, also when it no longer counts. For "open the price it used"."""
        ...


def day_of(at: datetime) -> date:
    """The day, in UTC, that decides which price counts."""
    if at.tzinfo is None:
        raise PricingError(
            "time_without_zone",
            "This time has no time zone, so the app cannot tell which price counted.",
            "Send the time in UTC, for example 2026-12-25T09:00:00Z.",
        )
    return at.astimezone(UTC).date()


def pick_price[P: PriceRecord](
    prices: Iterable[P], what: str, at: datetime, today: date, currency: str | None = None
) -> PriceAnswer[P]:
    """Choose the price that counts at ``at`` from all prices of one item and one way of buying."""
    every = sorted(prices, key=lambda price: (price.starts_on, price.id))
    day = day_of(at)
    started = [price for price in every if price.starts_on <= day]
    if not started:
        if every:
            reason = (
                f"There is no price for {what} on {day.isoformat()}. "
                f"The first one starts on {every[0].starts_on.isoformat()}."
            )
            return PriceAnswer(PriceStatus.UNKNOWN, None, reason, "Add the price of that date.")
        return PriceAnswer(
            PriceStatus.UNKNOWN,
            None,
            f"There is no price for {what}.",
            "Add the price in the price book, with a link to its source.",
        )
    newest = started[-1].starts_on
    latest = tuple(price for price in started if price.starts_on == newest)
    if len(latest) > 1:
        return PriceAnswer(
            PriceStatus.NEEDS_CHOICE,
            None,
            f"{len(latest)} prices for {what} start on {newest.isoformat()}.",
            "Open the price book and choose the one that counts.",
            candidates=latest,
        )
    chosen = latest[0]
    if currency is not None and chosen.currency != currency:
        return PriceAnswer(
            PriceStatus.OTHER_CURRENCY,
            None,
            f"The price for {what} is in {chosen.currency}, not in {currency}.",
            f"Add the price in {currency}. The app never converts a currency by itself.",
            candidates=latest,
        )
    return PriceAnswer(PriceStatus.KNOWN, chosen, needs_check=price_needs_check(chosen, today))

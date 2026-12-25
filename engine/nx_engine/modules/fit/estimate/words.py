"""Numbers for sentences."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

from nx_engine.contracts.pricing import MICROS_PER_UNIT, Money, round_half_even


def tokens(count: int | Fraction) -> str:
    """``26097500000`` is "26.1 billion", with three digits that count."""
    value = Fraction(count)
    for size, name in ((10**9, "billion"), (10**6, "million")):
        # 999.6 million is written as 1 billion
        if value >= size * Fraction(9995, 10_000):
            return f"{_three_digits(value / size)} {name}"
    return f"{round_half_even(value):,}"


def money(micros: int | Fraction, currency: str) -> str:
    """Large amounts in whole units, because cents would only look exact."""
    exact = Fraction(micros)
    if abs(exact) >= 100 * MICROS_PER_UNIT:
        return f"{round_half_even(exact / MICROS_PER_UNIT):,} {currency}"
    return Money(round_half_even(exact), currency).show()


def months(count: Fraction) -> str:
    if count < 1:
        return "less than a month"
    if count < 2:
        return "about a month" if count < Fraction(5, 4) else f"about {_three_digits(count)} months"
    return f"about {round_half_even(count):,} months"


def gpus(count: int) -> str:
    return "1 GPU" if count == 1 else f"{count:,} GPUs"


def plain(number: Decimal | Fraction | int) -> str:
    """``3`` and ``2.5``, without a tail of zeros."""
    text = f"{Decimal(round_half_even(Fraction(number) * 100)) / 100:,.2f}"
    return text.rstrip("0").rstrip(".")


def _three_digits(value: Fraction) -> str:
    places = 2 if value < 10 else 1 if value < 100 else 0
    shown = Decimal(round_half_even(value * 10**places)).scaleb(-places)
    text = f"{shown:,.{places}f}"
    return text.rstrip("0").rstrip(".") if places else text

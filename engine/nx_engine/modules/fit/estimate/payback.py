"""When does a tuned model on own GPUs pay back? Plain arithmetic, without any storage (FIT-5, FIT-6).

All amounts are micro-units of one currency, and all volumes are input and output tokens together.
Nothing is rounded here. ``docs/decisions/E06.3.md`` explains each choice.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction

MILLION = 1_000_000
SECONDS_PER_HOUR = 3600


class FitOutcome(StrEnum):
    PAYS = "pays"
    UNCERTAIN = "uncertain"  # only the best case pays, or nobody knows what one GPU can carry
    DOES_NOT_PAY = "does_not_pay"
    UNKNOWN = "unknown"  # a number is missing. The app asks for it and never guesses


class FitMissing(StrEnum):
    """A number that only the user can give."""

    VOLUME = "volume"
    REPLACED_PRICE = "replaced_price"
    GPU_PRICE = "gpu_price"
    TRAINING_COST = "training_cost"
    SPEED = "speed"


@dataclass(frozen=True, slots=True, kw_only=True)
class Serving:
    """The GPUs that would serve the tuned model."""

    gpu_hour: Fraction | None
    """What one GPU costs in an hour. Zero for a GPU that the customer counts as free."""
    at_least: int = 1
    """GPUs that run in any case, for example two so that one can fail."""
    hours_per_month: Fraction = Fraction(730)
    """The hours that are paid. This includes the hours in which the GPUs have nothing to do."""
    other_per_month: Fraction = Fraction(0)
    tokens_per_second: Fraction | None = None
    """What one GPU processes. None means that nobody has measured it."""
    peak_factor: Fraction = Fraction(1)
    """How much busier the busiest time is than the average."""

    @property
    def tokens_per_gpu(self) -> Fraction | None:
        """The monthly volume that one GPU can carry, with room for the busiest time."""
        if self.tokens_per_second is None:
            return None
        return self.tokens_per_second * self.hours_per_month * SECONDS_PER_HOUR / self.peak_factor

    def gpus_for(self, volume: Fraction | int) -> int:
        carries = self.tokens_per_gpu
        return self.at_least if carries is None else max(self.at_least, _ceil(volume / carries))

    def peak_speed(self, volume: Fraction | int) -> Fraction:
        """The tokens per second that all GPUs together need at the busiest time."""
        return Fraction(volume) * self.peak_factor / (self.hours_per_month * SECONDS_PER_HOUR)

    def busy_share(self, volume: Fraction | int, gpus: int) -> Fraction | None:
        """The share of the paid GPU time in which they work."""
        if self.tokens_per_second is None:
            return None
        paid = self.tokens_per_second * self.hours_per_month * SECONDS_PER_HOUR * gpus
        return Fraction(volume) / paid

    def per_month(self, gpus: int) -> Fraction | None:
        if self.gpu_hour is None:
            return None
        return self.gpu_hour * self.hours_per_month * gpus + self.other_per_month


@dataclass(frozen=True, slots=True, kw_only=True)
class BreakEven:
    """The monthly volume from which the own GPUs cost no more than the model they replace."""

    volume: Fraction | None
    """None means never: more tokens need more GPUs, and these cost more than they save."""
    gpus: int | None = None

    @property
    def tokens(self) -> int | None:
        return None if self.volume is None else _ceil(self.volume)


def break_even(
    per_million: Fraction, serving: Serving, *, spread_per_month: Fraction = Fraction(0)
) -> BreakEven | None:
    """``spread_per_month`` is one-time cost, spread over the months in which it has to come back.

    With n GPUs the volume is (n × GPU month + other cost) ÷ price. It counts only if n GPUs can
    also carry it, so the smallest such n is the answer. None when the GPU price is unknown.
    """
    if serving.gpu_hour is None:
        return None
    each = serving.gpu_hour * serving.hours_per_month
    fixed = serving.other_per_month + spread_per_month
    price = per_million / MILLION
    if price <= 0:
        return BreakEven(volume=None)
    gpus = serving.at_least
    carries = serving.tokens_per_gpu
    if carries is not None:
        gain = carries * price - each  # what one full GPU saves
        if gain < 0 or (gain == 0 and fixed > 0):
            return BreakEven(volume=None)
        if gain > 0:
            gpus = max(gpus, _ceil(fixed / gain))
    return BreakEven(volume=(gpus * each + fixed) / price, gpus=gpus)


class FitCaseName(StrEnum):
    LOW = "low"  # the least favourable: the lowest volume and the highest one-time cost
    EXPECTED = "expected"
    HIGH = "high"


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseInput:
    name: FitCaseName
    volume: int
    one_time: Fraction


@dataclass(frozen=True, slots=True, kw_only=True)
class Case:
    name: FitCaseName
    volume: int
    one_time: Fraction
    gpus: int
    busy_share: Fraction | None
    replaced_per_month: Fraction
    """What the tokens cost today."""
    serving_per_month: Fraction
    saving_per_month: Fraction
    net: Fraction
    """All savings of the chosen months, less the one-time cost."""
    payback_months: Fraction | None
    """None means never."""


def work_out(given: CaseInput, per_million: Fraction, serving: Serving, months: int) -> Case | None:
    """One case, or None when the GPU price is unknown."""
    gpus = serving.gpus_for(given.volume)
    cost = serving.per_month(gpus)
    if cost is None:
        return None
    replaced = per_million * given.volume / MILLION
    saving = replaced - cost
    return Case(
        name=given.name,
        volume=given.volume,
        one_time=given.one_time,
        gpus=gpus,
        busy_share=serving.busy_share(given.volume, gpus),
        replaced_per_month=replaced,
        serving_per_month=cost,
        saving_per_month=saving,
        net=saving * months - given.one_time,
        payback_months=given.one_time / saving if saving > 0 else None,
    )


def judge(cases: dict[FitCaseName, Case], missing: set[FitMissing]) -> FitOutcome:
    """A saving has to be above zero in the expected case. A "no" needs no measured speed, because
    more GPUs would only cost more."""
    if missing - {FitMissing.SPEED} or len(cases) < len(FitCaseName):
        return FitOutcome.UNKNOWN
    if cases[FitCaseName.HIGH].net <= 0:
        return FitOutcome.DOES_NOT_PAY
    if cases[FitCaseName.EXPECTED].net <= 0 or FitMissing.SPEED in missing:
        return FitOutcome.UNCERTAIN
    return FitOutcome.PAYS


def _ceil(value: Fraction | int) -> int:
    return math.ceil(value)

"""An estimate as it is stored, sent and shown."""

from __future__ import annotations

from datetime import date

from pydantic import Field

from nx_engine.core.types import BigInt, ContractModel, Id, Money, UtcDatetime

from .inputs import FitEstimateInputs
from .payback import FitCaseName, FitMissing, FitOutcome


class FitQuestion(ContractModel):
    """A number that is missing."""

    about: FitMissing
    text: str
    next_step: str


class FitPrice(ContractModel):
    """A price that went into the estimate."""

    price_id: str | None = Field(description="Empty for a rate that the user typed.")
    text: str = Field(description="What it is a price for.")
    amount: Money
    per: str = Field(description="`1M tokens` or `GPU hour`.")
    source_url: str | None = None
    read_on: date | None = None
    notes: list[str] = Field(default_factory=list)


class FitTrainingCost(ContractModel):
    """The cost of all runs, and other one-time cost."""

    low: Money
    high: Money
    basis: str


class FitCase(ContractModel):
    name: FitCaseName
    volume: BigInt
    gpus: int
    busy_percent: float | None = Field(description="Of the paid GPU time. Empty when not known.")
    replaced_per_month: Money = Field(description="What these tokens cost today.")
    serving_per_month: Money = Field(description="With the hours in which the GPUs are idle.")
    saving_per_month: Money
    one_time: Money
    net: Money = Field(description="The savings of all months, less the one-time cost.")
    payback_months: float | None = Field(description="Empty means never.")


class FitBreakEven(ContractModel):
    """The volume from which own GPUs cost no more than the model they replace."""

    tokens: BigInt | None = Field(description="A month. Empty means never.")
    gpus: int | None
    text: str


class FitEstimateResult(ContractModel):
    """What the calculation found, in numbers and in words."""

    outcome: FitOutcome
    currency: str
    headline: str
    detail: str
    next_step: str
    questions: list[FitQuestion]
    cases: list[FitCase]
    replaced_price: FitPrice | None
    gpu_price: FitPrice | None
    training: FitTrainingCost | None
    break_even: FitBreakEven | None = Field(description="Running cost only.")
    break_even_with_training: FitBreakEven | None = Field(
        description="With the one-time cost, spread over the chosen months."
    )
    gpu_note: str = Field(description="Why it needs this number of GPUs.")
    peak_tokens_per_second: BigInt | None = Field(
        description="What all GPUs together must process at the busiest time."
    )
    assumptions: list[str]
    left_out: list[str]
    dataset_rows: int | None = Field(description="Rows of the dataset when this was worked out.")


class FitEstimate(ContractModel):
    """A saved estimate. It never changes. A newer one takes its place."""

    id: Id | None = Field(description="Empty for a preview.")
    line_id: Id
    project_id: Id
    created_at: UtcDatetime
    inputs: FitEstimateInputs
    result: FitEstimateResult
    changed_since: list[str] = Field(
        description="Not empty: it is out of date, and these are the reasons."
    )

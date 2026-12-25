"""What a month looks like for finance. A closed month is kept in this form."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from nx_engine.contracts.cost import Activity
from nx_engine.core.types import ContractModel, Money, UtcDatetime

from ..names import CostOwner


class CodeKind(StrEnum):
    """What the finance system of the customer can have a code for."""

    BUSINESS_UNIT = "business_unit"
    COST_CENTRE = "cost_centre"
    ACTIVITY = "activity"


class LineCountsWhen(StrEnum):
    """When a model line counts towards the price of a month."""

    LIVE_FOR_DAYS = "live_for_days"
    """It was live on a number of days."""
    LIVE_ON_LAST_DAY = "live_on_last_day"


class RunKind(StrEnum):
    FIRST_MODEL = "first_model"
    """Its model was the first of its line to go live."""
    RETRAIN = "retrain"
    """Its model went live after another version of the line."""
    EXPERIMENT = "experiment"
    """Its model has not gone live."""


class CostExactAmount(ContractModel):
    """An amount with all its digits, for example `0.0000001`."""

    exact: str
    currency: str


class CostCharge(ContractModel):
    """One row of the file: costs of one kind, for one owner, from one month."""

    original_month: str = Field(
        description="When the costs occurred. An earlier month than that of the file means that "
        "they arrived after that month was closed."
    )
    business_unit: str | None = Field(description="Empty when it is not assigned.")
    business_unit_code: str
    cost_centre: str | None = Field(description="Empty when it is not assigned.")
    cost_centre_code: str
    project: CostOwner | None
    line: CostOwner | None
    activity: Activity
    activity_code: str
    entries: int
    corrections: int
    open_entries: int = Field(description="Costs without a price. They are not in the amount.")
    amount: Money | None = Field(description="Rounded. Empty when it is free or has no price.")
    exact_amount: str | None = Field(description="Empty when none of the costs has a price.")
    currency: str | None = Field(description="Empty when it is free or has no price.")


class CostCountingRule(ContractModel):
    """Which model lines, retrains and experiments count towards the price."""

    line_counts_when: LineCountsWhen = LineCountsWhen.LIVE_FOR_DAYS
    at_least_days: int = Field(default=1, ge=1, le=28)
    count_retrains: bool = False
    count_experiments: bool = False


class CostLineCount(ContractModel):
    """A model line, and why it counts or does not."""

    line: CostOwner
    project: CostOwner
    deleted: bool
    days_live: int
    versions: list[str] = Field(description="Those that were live in the month.")
    counts: bool
    reason: str


class CostRunCount(ContractModel):
    """A training run that cost something, and why it counts or does not."""

    job_id: str
    line: CostOwner | None
    project: CostOwner | None
    first_cost_at: UtcDatetime
    kind: RunKind
    version: str | None
    counts: bool
    reason: str


class CostMonthSummary(ContractModel):
    """The sums of a month."""

    amounts: list[Money]
    exact_amounts: list[CostExactAmount]
    entries: int
    corrections: int
    open_entries: int
    counted_lines: int
    counted_retrains: int
    counted_experiments: int


class CostMonthReport(ContractModel):
    """A month for finance. It is final once `closed_at` is there."""

    month: str
    closed_at: UtcDatetime | None
    summary: CostMonthSummary
    charges: list[CostCharge]
    rule: CostCountingRule
    rule_text: str
    lines: list[CostLineCount]
    runs: list[CostRunCount]
    live_times_known: bool = Field(
        description="False when the model registry is off, so that nobody could tell what was live."
    )

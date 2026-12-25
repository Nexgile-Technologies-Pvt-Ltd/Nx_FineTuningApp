"""What the break-even chart shows."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from nx_engine.core.types import BigInt, ContractModel

from ..estimate.result import FitBreakEven, FitPrice, FitQuestion


class FitRivalsOutcome(StrEnum):
    PAYS = "pays"  # the planned volume is above every bar
    BELOW = "below"  # it is below the bar of the cheapest model
    NEVER = "never"  # no volume beats the cheapest model
    VOLUME_UNKNOWN = "volume_unknown"
    NOTHING_TO_COMPARE = "nothing_to_compare"  # no model passes, or none of them has a price
    GPU_PRICE_UNKNOWN = "gpu_price_unknown"


class FitRival(ContractModel):
    """A model that passes the test. One bar of the chart."""

    model_id: str
    name: str
    tested: str = Field(description="Its result, for example “184 of 200 cases”.")
    price: FitPrice
    break_even: FitBreakEven = Field(description="Without tokens: never.")
    more_gpus: bool = Field(description="The volume needs more GPUs than the user entered.")


class FitLeftOutModel(ContractModel):
    """A tested model that has no bar."""

    name: str
    passes: bool
    reason: str


class FitRivals(ContractModel):
    """Every model that passes, the one that is hardest to beat first."""

    outcome: FitRivalsOutcome
    headline: str
    action: str | None = Field(description="Empty when nobody has to act.")
    test_set: str | None = Field(description="The one that all models were tested on.")
    cases: int
    currency: str
    gpu: FitPrice | None
    gpus: int = Field(description="GPUs that run in any case.")
    rivals: list[FitRival]
    left_out: list[FitLeftOutModel]
    question: FitQuestion | None
    notes: list[str]
    current_volume: BigInt | None = Field(description="From the imported token use.")
    current_note: str
    planned_volume: BigInt | None

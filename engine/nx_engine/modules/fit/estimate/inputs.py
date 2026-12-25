"""What the user can change in an estimate. An estimate is stored with exactly these inputs."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from nx_engine.core.types import BigInt, ContractModel, Id, Money

Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Share = Annotated[Decimal, Field(ge=0, le=1)]
Volume = Annotated[BigInt, Field(ge=0, le=10**15)]


class FitReplacedModel(ContractModel):
    """The model that does this work today. Its price comes from the price book."""

    model: Name
    path: Name


class FitServingInput(ContractModel):
    """The GPUs that would serve the tuned model."""

    gpu: Name | None = Field(default=None, description="A GPU from the price book.")
    path: Name | None = Field(default=None, description="Where it is rented.")
    own_hourly: Money | None = Field(
        default=None,
        description="An internal rate for a GPU that the customer already owns. Zero is allowed. "
        "It wins over the price book.",
    )
    at_least: int = Field(default=2, ge=1, le=10_000, description="GPUs that run in any case.")
    hours_per_month: Decimal = Field(
        default=Decimal(730), gt=0, le=744, description="Paid hours, with idle ones."
    )
    other_per_month: Money | None = Field(
        default=None, description="For example storage or a support contract."
    )
    tokens_per_second: Decimal | None = Field(
        default=None, gt=0, le=10**9, description="What one GPU processes. Measured, not guessed."
    )
    speed_note: Note = Field(default="", description="Where this number comes from.")
    peak_factor: Decimal = Field(
        default=Decimal(3), ge=1, le=1_000, description="Busiest time against the average."
    )


class FitTrainingInput(ContractModel):
    """Either the cost of one run, or what the app needs to work it out."""

    runs: int = Field(default=3, ge=0, le=1_000, description="Runs until one of them is good.")
    low: Money | None = Field(default=None, description="The cost of one run. It wins.")
    high: Money | None = None
    note: Note = Field(default="", description="Where a typed cost comes from.")
    model_id: Name | None = Field(default=None, description="The base model, from the catalogue.")
    average_tokens: int | None = Field(default=None, ge=1, le=10_000_000)
    epochs: Decimal = Field(default=Decimal(3), gt=0, le=1_000)
    weight_bits: Literal[16, 8, 4] = 16
    target_id: Name = Field(default="local", description="Where it would run.")


class FitEstimateInputs(ContractModel):
    """Every number behind an estimate. What is empty is unknown, and the app asks for it."""

    volume: Volume | None = Field(
        default=None, description="Input and output tokens a month that the tuned model takes over."
    )
    volume_low: Volume | None = Field(default=None, description="Empty: a quarter less.")
    volume_high: Volume | None = Field(default=None, description="Empty: a quarter more.")
    volume_note: Note = ""
    input_share: Share = Field(default=Decimal("0.8"), description="The rest is output.")
    cached_share_of_input: Share = Decimal(0)
    typical_input_tokens: int | None = Field(
        default=None,
        ge=0,
        le=100_000_000,
        description="The usual length of a prompt. Some models cost more for long ones.",
    )
    replaces: FitReplacedModel | None = None
    serving: FitServingInput = FitServingInput()
    training: FitTrainingInput = FitTrainingInput()
    other_one_time: Money | None = Field(
        default=None, description="For example labelling, test cases or a teacher model."
    )
    months: int = Field(
        default=12,
        ge=1,
        le=120,
        description="The time in which the one-time cost has to come back.",
    )
    dataset_version_id: Id | None = None
    task: Note | None = Field(default=None, description="The task in the imported token use.")

    @model_validator(mode="after")
    def _volumes_in_order(self) -> Self:
        if self.volume is None and (self.volume_low is not None or self.volume_high is not None):
            raise ValueError("Enter the expected volume first, then a low or a high one.")
        if self.volume is not None:
            low, high = self.volumes()
            if not low <= self.volume <= high:
                raise ValueError(
                    "The low volume cannot be above the expected one, and the high volume cannot "
                    "be below it."
                )
        return self

    @model_validator(mode="after")
    def _training_costs_in_order(self) -> Self:
        low, high = self.training.low, self.training.high
        if low and high and low.amount_micros > high.amount_micros:
            raise ValueError("The low cost of a run cannot be above the high one.")
        if high and not low:
            raise ValueError("Enter the low cost of a run too.")
        return self

    def volumes(self) -> tuple[int, int]:
        """The low and the high volume: 25% around the expected one when nothing was entered."""
        expected = self.volume or 0
        low = expected * 3 // 4 if self.volume_low is None else self.volume_low
        high = expected * 5 // 4 if self.volume_high is None else self.volume_high
        return low, high

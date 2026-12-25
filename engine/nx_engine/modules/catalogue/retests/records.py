"""What the app keeps about a test of new base models, and what it says at the end."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from nx_engine.contracts.compute import FitResult
from nx_engine.contracts.evaluation import Difference
from nx_engine.core.types import ContractModel, Money, UtcDatetime


class RetestState(StrEnum):
    ASKS = "asks"
    """It was due by the schedule, and a person has to say yes to the cost."""

    RUNNING = "running"
    WAITING = "waiting"
    """A test or a training inside it is paused. It goes on when that goes on."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_open(self) -> bool:
        return self in (RetestState.ASKS, RetestState.RUNNING, RetestState.WAITING)


class RetestTrigger(StrEnum):
    PERSON = "person"
    SCHEDULE = "schedule"


class RetestOutcome(StrEnum):
    KEEP = "keep"
    RETUNE = "retune"
    """A candidate that was tuned on a new base model is clearly better, or equally good and
    clearly cheaper."""

    STOP_TUNING = "stop_tuning"
    """A new model is good enough as it is."""


class RetestStep(StrEnum):
    """In this order. Each model takes them alone, one after the other."""

    LOADING = "loading"
    UNTUNED = "untuned"
    TRAINING = "training"
    TUNED = "tuned"
    DONE = "done"


class RetestNumbers(ContractModel):
    """What one test run says about one model, against the live version on the same cases."""

    run_id: str
    cases: int
    passed: int
    errors: int
    rate: float
    low: float | None
    high: float | None
    passes: bool | None = Field(
        description="Whether it passes the policy of the model line. None: nobody can say it."
    )
    why: str = Field(description="The rule that it does not pass, or why nobody can say it.")
    saw_blind: bool
    difference: Difference | None = Field(description="None: the live version was not compared.")
    change: float | None
    change_low: float | None
    change_high: float | None
    cost_per_1000: Money | None
    p95_ms: int | None


class RetestTokens(ContractModel):
    """How long the training rows are for the tokenizer of the new model."""

    same_tokenizer: bool
    rows: int = Field(description="So many rows were counted.")
    before: int | None = Field(description="Tokens with the tokenizer of today.")
    after: int
    longest: int
    limit_before: int
    limit: int = Field(description="The new length limit, so that no more rows are cut than now.")


class RetestTraining(ContractModel):
    """The estimate of `compute` for the same training with the new model."""

    fit: FitResult | None
    headline: str
    low: Money | None
    high: Money | None
    low_seconds: int | None
    high_seconds: int | None


class RetestModel(ContractModel):
    """One new model in a test."""

    model_id: str
    model_name: str
    step: RetestStep = RetestStep.LOADING
    not_tested: str | None = Field(default=None, description="Why the untuned model has no result.")
    not_tuned: str | None = Field(
        default=None, description="Why there is no candidate, or no result of it."
    )
    tokens: RetestTokens | None = None
    training: RetestTraining | None = None
    untuned: RetestNumbers | None = None
    tuned: RetestNumbers | None = None
    live_cost: Money | None = Field(
        default=None, description="What 1,000 answers of the live version cost in the same test."
    )
    load_id: str | None = Field(default=None, description="The download that this test started.")
    open_run_id: str | None = Field(default=None, description="The test run that is going on.")
    training_run_id: str | None = None
    version_id: str | None = None
    version_name: str | None = None


class RetestCost(ContractModel):
    """What a whole test costs. The parts that nobody knows are named and not guessed."""

    low: Money | None
    high: Money | None
    is_complete: bool = Field(description="False: a part of the cost is not known.")
    notes: list[str]
    download_bytes: int | None = Field(description="What still has to be loaded.")
    low_seconds: int | None
    high_seconds: int | None


class Retest(ContractModel):
    id: str
    project_id: str
    line_id: str
    trigger: RetestTrigger
    started_by: str
    state: RetestState
    says: str = Field(default="", description="What happens now, or what it waits for.")
    tune: bool = Field(description="Also tune a candidate on each new model.")
    live_version_id: str
    live_version_name: str
    live_model_name: str = Field(description="The base model of the live version.")
    test_set_id: str
    test_set_name: str
    test_set_version: int
    models: list[RetestModel]
    cost: RetestCost
    outcome: RetestOutcome | None = None
    best_model_id: str | None = None
    headline: str = ""
    detail: str = ""
    next_step: str = ""
    fit_verdict_id: str | None = Field(
        default=None, description="The new answer of the fit check, after “stop tuning”."
    )
    created_at: UtcDatetime
    ended_at: UtcDatetime | None = None


class RetestEvery(StrEnum):
    MONTH = "month"
    QUARTER = "quarter"


class RetestSchedule(ContractModel):
    every: RetestEvery | None = Field(default=None, description="None: only when somebody asks.")
    starts_alone: bool = False
    tune: bool = False
    most_cost: Money | None = Field(
        default=None,
        description="It starts alone only when the whole cost is known and not above this.",
    )
    next_at: UtcDatetime | None = None
    note: str = Field(default="", description="What the last look by the schedule found.")

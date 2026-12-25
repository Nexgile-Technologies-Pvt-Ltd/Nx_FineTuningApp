"""Routes of the cheaper options and of the prompts. The app adds `/api/v1/fit` in front."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter
from pydantic import Field, StringConstraints

from nx_engine.contracts import pricing
from nx_engine.contracts.evaluation import RunState
from nx_engine.contracts.fit import Fit
from nx_engine.core import registry
from nx_engine.core.types import BigInt, ContractModel, Id, Money, UtcDatetime

from ..service import FitService
from .compare import FitOptionKind
from .prompts import FitPromptSource, Prompt
from .service import Comparison, Download, OptionResult, Plan, Request, measured_of

router = APIRouter()

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


def _fit() -> FitService:
    return cast(FitService, registry.get(Fit))


# --- prompts ------------------------------------------------------------------------------------------


class FitPrompt(ContractModel):
    """One version of the prompt of a model line. It never changes."""

    id: Id
    line_id: Id
    number: int
    source: FitPromptSource
    text: str
    note: str = Field(description="Where it comes from.")
    based_on: Id | None
    created_at: UtcDatetime


class FitPromptInput(ContractModel):
    line_id: Id
    text: Annotated[str, StringConstraints(max_length=200_000)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    based_on: Id | None = None


class FitPromptImprovement(ContractModel):
    """Improve a prompt with training examples. Test cases are never used."""

    dataset_version_id: Id
    examples: int = Field(default=5, ge=1, le=20)
    model_id: Name | None = Field(
        default=None, description="A model that rewrites the instructions. Empty: only examples."
    )


@router.get("/prompts")
def list_fit_prompts(line_id: Id) -> list[FitPrompt]:
    """Return every version of the prompt of a line, the newest first."""
    return [_prompt(one) for one in _fit().prompts.all(line_id)]


@router.post("/prompts", status_code=201, openapi_extra={"x-audit": ["fit.prompt_saved"]})
def save_fit_prompt(body: FitPromptInput) -> FitPrompt:
    """Save a prompt as a new version."""
    return _prompt(
        _fit().prompts.save(body.line_id, body.text, note=body.note, based_on=body.based_on)
    )


@router.post(
    "/prompts/{prompt_id}/improve",
    status_code=201,
    openapi_extra={"x-audit": ["fit.prompt_saved"]},
)
def improve_fit_prompt(prompt_id: Id, body: FitPromptImprovement) -> FitPrompt:
    """Make a new version with training examples, and with a rewrite if a model is named."""
    return _prompt(
        _fit().prompts.improve(
            prompt_id, body.dataset_version_id, count=body.examples, model_id=body.model_id
        )
    )


def _prompt(one: Prompt) -> FitPrompt:
    return FitPrompt(
        id=one.id,
        line_id=one.line_id,
        number=one.number,
        source=one.source,
        text=one.text,
        note=one.note,
        based_on=one.based_on,
        created_at=one.created_at,
    )


# --- what can be tested -------------------------------------------------------------------------------


class FitDownload(ContractModel):
    """A small model that could be tested without a provider."""

    id: str
    name: str
    bytes: BigInt | None


class FitTestSet(ContractModel):
    id: Id
    name: str
    version: int
    open_cases: int
    blind_cases: int


class FitModelChoice(ContractModel):
    id: str
    name: str
    here: bool = Field(description="On this computer. A test then costs nothing at a provider.")
    per_million: Money | None = Field(
        description="1M tokens with 80% input and 20% output. Empty when the price is not known."
    )


class FitDatasetChoice(ContractModel):
    id: Id
    name: str


class FitOptionsSetup(ContractModel):
    """Everything that the screen offers for a comparison."""

    test_sets: list[FitTestSet]
    models: list[FitModelChoice]
    downloads: list[FitDownload]
    datasets: list[FitDatasetChoice] = Field(description="Frozen ones, to improve a prompt with.")
    has_passages: bool
    model_id: str | None = Field(description="The model of the newest estimate.")
    question_tokens: int | None = Field(description="From the imported token use.")


@router.get("/options/setup")
def get_options_setup(line_id: Id) -> FitOptionsSetup:
    """Return what can be tested for a line."""
    fit = _fit()
    found = fit.comparisons.setup(line_id)
    latest = fit.estimates.latest(line_id)
    inputs = latest.inputs if latest else fit.estimates.propose(line_id).inputs
    known = {one.id for one in found.models}
    model = inputs.replaces.model if inputs.replaces else None
    return FitOptionsSetup(
        test_sets=[
            FitTestSet(
                id=one.id,
                name=one.name,
                version=one.version,
                open_cases=one.open_cases,
                blind_cases=one.blind_cases,
            )
            for one in found.test_sets
        ],
        models=[
            FitModelChoice(
                id=one.id, name=one.name, here=one.here, per_million=_money(one.per_million)
            )
            for one in found.models
        ],
        downloads=[_download(one) for one in found.downloads],
        datasets=[
            FitDatasetChoice(id=one.id, name=f"{one.dataset_name}, version {one.number}")
            for one in fit.datasets_of(line_id)
        ],
        has_passages=found.has_passages,
        model_id=model if model in known else None,
        question_tokens=inputs.typical_input_tokens,
    )


# --- a comparison -------------------------------------------------------------------------------------


class FitComparisonInput(ContractModel):
    line_id: Id
    test_set_id: Id
    model_id: Name = Field(description="The model that does this work today.")
    prompt_id: Id | None = Field(
        default=None, description="Empty: the app starts from a plain prompt."
    )
    improved_prompt_id: Id | None = None
    small_models: list[Name] = Field(default=[], max_length=5)
    off: dict[FitOptionKind, str] = Field(
        default={}, description="Options that are switched off, each with the reason."
    )
    question_tokens: int | None = Field(default=None, ge=1, le=10_000_000)


class FitComparisonStart(FitComparisonInput):
    seen_cost: Money | None = Field(
        description="The highest cost that the user has seen. Empty when it is not known."
    )


class FitOption(ContractModel):
    """One option, before or after the test."""

    key: str
    kind: FitOptionKind
    label: str
    model_id: str | None
    prompt_id: str | None
    not_tested: str | None = Field(description="Why it is not tested. Empty when it is.")
    switched_off: bool
    downloads: list[FitDownload]


class FitComparisonPlan(ContractModel):
    """What a comparison would do. Nothing has started."""

    options: list[FitOption]
    prompt: str = Field(description="The prompt that counts as the current one.")
    starts_plain: bool = Field(
        description="There is no current prompt, so the app starts from a plain one."
    )
    cases: int
    most_cost: Money | None = Field(description="Empty when it is not known.")
    cost_note: str
    allowed: bool = Field(description="Whether the budget allows it.")
    budget_reason: str
    budget_next_step: str


class FitOptionScore(ContractModel):
    cases: int
    passed: int
    errors: int = Field(description="Cases without an answer. They count as wrong.")
    rate: float | None
    low: float | None = Field(description="Of the 95% interval.")
    high: float | None


class FitOptionResult(ContractModel):
    option: FitOption
    state: RunState | None = Field(description="Empty when it is not tested.")
    cases_done: int
    cases_total: int
    score: FitOptionScore | None
    passes: bool | None = Field(description="Empty when the rules could not be applied.")
    assessment: str | None = Field(description="Why it passes or not, in one sentence.")
    cost_per_1000: Money | None = Field(description="For 1,000 cases. Empty means not known.")
    latency_p50_ms: int | None
    latency_p95_ms: int | None
    problem: str | None
    run_id: str | None
    suggested: bool
    as_good_as_best: bool


class FitComparison(ContractModel):
    """The cheaper options on one version of one test set."""

    id: Id
    line_id: Id
    created_at: UtcDatetime
    cancelled_at: UtcDatetime | None
    test_set_id: str
    test_set_name: str
    test_set_version: int = Field(description="All options were tested on this version.")
    newer_test_set: int | None = Field(description="The version in use now, if it is another one.")
    running: bool
    headline: str
    detail: str
    results: list[FitOptionResult]


@router.post(
    "/options/plan", openapi_extra={"x-audit": "It works out the cost and starts nothing."}
)
def plan_comparison(body: FitComparisonInput) -> FitComparisonPlan:
    """Say which options would be tested, and what that costs at most."""
    return _plan(_fit().comparisons.plan(_request(body)))


@router.post("/options", status_code=202, openapi_extra={"x-audit": ["fit.comparison_started"]})
def start_comparison(body: FitComparisonStart) -> FitComparison:
    """Test the options. When it can cost something, `seen_cost` has to be the cost of the plan."""
    seen = body.seen_cost
    return _comparison(
        _fit().comparisons.start(
            _request(body),
            seen_cost=pricing.Money(seen.amount_micros, seen.currency) if seen else None,
            cost_is_known=seen is not None,
        )
    )


@router.get("/options")
def list_comparisons(line_id: Id) -> list[FitComparison]:
    """Return the newest 20 comparisons of a line, the newest first."""
    return [_comparison(one) for one in _fit().comparisons.of_line(line_id, limit=20)]


@router.get("/options/{comparison_id}")
def get_comparison(comparison_id: Id) -> FitComparison:
    """Return one comparison with its results so far."""
    return _comparison(_fit().comparisons.get(comparison_id))


@router.post(
    "/options/{comparison_id}/cancel",
    openapi_extra={"x-audit": ["fit.comparison_cancelled"]},
)
def cancel_comparison(comparison_id: Id) -> FitComparison:
    """Stop the options that still run. Finished ones keep their results."""
    return _comparison(_fit().comparisons.cancel(comparison_id))


def _request(body: FitComparisonInput) -> Request:
    return Request(
        line_id=body.line_id,
        test_set_id=body.test_set_id,
        model_id=body.model_id,
        prompt_id=body.prompt_id,
        improved_prompt_id=body.improved_prompt_id,
        small_models=tuple(body.small_models),
        off=body.off,
        question_tokens=body.question_tokens,
    )


def _plan(found: Plan) -> FitComparisonPlan:
    return FitComparisonPlan(
        options=[_option(OptionResult(option=one)) for one in found.options],
        prompt=found.prompt,
        starts_plain=found.starts_plain,
        cases=found.test_set.open_cases,
        most_cost=_money(found.most_cost),
        cost_note=found.cost_note,
        allowed=found.budget.allowed,
        budget_reason=found.budget.reason,
        budget_next_step=found.budget.next_step or "",
    )


def _comparison(found: Comparison) -> FitComparison:
    return FitComparison(
        id=found.id,
        line_id=found.line_id,
        created_at=found.created_at,
        cancelled_at=found.cancelled_at,
        test_set_id=found.test_set_id,
        test_set_name=found.test_set_name,
        test_set_version=found.test_set_version,
        newer_test_set=found.newer_test_set,
        running=found.is_running,
        headline=found.finding.headline,
        detail=found.finding.detail,
        results=[_result(one, found) for one in found.results],
    )


def _result(found: OptionResult, comparison: Comparison) -> FitOptionResult:
    run, numbers = found.run, measured_of(found)
    return FitOptionResult(
        option=_option(found),
        state=run.state if run else None,
        cases_done=run.cases_done if run else 0,
        cases_total=run.cases_total if run else 0,
        score=FitOptionScore(
            cases=numbers.cases,
            passed=numbers.passed,
            errors=numbers.errors,
            rate=numbers.rate,
            low=numbers.low,
            high=numbers.high,
        )
        if numbers
        else None,
        passes=numbers.passes if numbers else None,
        assessment=found.assessment.summary if found.assessment else None,
        cost_per_1000=_money(numbers.cost) if numbers else None,
        latency_p50_ms=run.performance.latency_p50_ms if run else None,
        latency_p95_ms=run.performance.latency_p95_ms if run else None,
        problem=found.problem,
        run_id=found.option.run_id,
        suggested=comparison.finding.suggested == found.option.key,
        as_good_as_best=found.option.key in comparison.finding.as_good,
    )


def _option(found: OptionResult) -> FitOption:
    one = found.option
    return FitOption(
        key=one.key,
        kind=one.kind,
        label=one.label,
        model_id=one.model_id,
        prompt_id=one.prompt_id,
        not_tested=one.not_tested,
        switched_off=one.switched_off,
        downloads=[_download(place) for place in one.downloads],
    )


def _download(one: Download) -> FitDownload:
    return FitDownload(id=one.id, name=one.name, bytes=one.bytes)


def _money(amount: pricing.Money | None) -> Money | None:
    if amount is None:
        return None
    return Money(amount_micros=amount.rounded().micros, currency=amount.currency)

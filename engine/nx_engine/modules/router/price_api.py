"""Routes for the prices of all ways to an answer, and for the hours of own GPUs."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response
from pydantic import Field

from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.pricing import OwnGpuRate, TokenPrice
from nx_engine.contracts.router import ModelKind
from nx_engine.core.types import ContractModel, Money
from nx_engine.modules.router.own_gpus import (
    THIS_COMPUTERS_GPUS,
    GpuPlan,
    OwnGpuPrice,
    is_own_gpu,
)
from nx_engine.modules.router.price_paths import PricedPath, Size
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.web import Service, logs, money_view

router = APIRouter()

Tokens = Annotated[int, Field(ge=0, le=100_000_000)]


class OwnGpuPlan(ContractModel):
    """What a person says about GPUs that are paid by the hour."""

    gpu: Annotated[str, Field(min_length=1, max_length=300)] = Field(
        description="As in the price book."
    )
    gpu_count: Annotated[int, Field(ge=1, le=1_000)] = 1
    hours_per_day: Annotated[int, Field(ge=1, le=24)] = Field(
        default=24, description="The hours that are paid, idle time included."
    )
    tokens_per_day: Annotated[int, Field(ge=1, le=10**15)] = Field(
        description="What you expect. Measured tokens replace it after the first full day."
    )


class OwnGpuPriceView(ContractModel):
    """The price for tokens with everything it assumes."""

    plan: OwnGpuPlan
    hourly: Money | None = Field(description="For one GPU and one hour.")
    price_id: str | None
    starts_on: date | None
    per_million: Money | None
    problem: str | None
    next_step: str | None
    is_measured: bool = Field(description="False: the tokens are what the person expects.")
    paid_hours: int
    tokens: int = Field(description="Those that the paid hours are spread over.")
    days: int
    use_percent: float | None = Field(
        description="The part of the paid hours in which the GPUs worked. None: not measured."
    )
    tokens_per_second: int | None = Field(description="Measured while they worked.")
    per_million_at_full_use: Money | None


class OwnGpusView(ContractModel):
    """GPUs that a person can enter the hours of."""

    id: str = Field(description="`local`, or the ID of a model that is paid as an own GPU.")
    name: str | None = Field(description="None for this computer.")
    path: str = Field(description="The way of buying that the price book needs.")
    price: OwnGpuPriceView | None = Field(description="None: nobody entered anything yet.")


class PathRates(ContractModel):
    """Prices for 1M tokens."""

    input: Money
    output: Money
    cached_input: Money | None = Field(description="None: cached input costs like any other.")
    over_input_tokens: int


class PathView(ContractModel):
    name: str
    model_id: str | None
    kind: ModelKind | None
    path: str | None = Field(description="As in the price book. None: nobody entered it.")
    path_kind: Literal["direct", "marketplace", "cloud_region", "own_gpu"] | None
    provider: str | None
    region: str | None
    target_id: str | None = Field(description="None: no service is set up for this way.")
    rates: PathRates | None = Field(description="For requests of this size.")
    own_gpu: OwnGpuPriceView | None
    is_free: bool = Field(description="On this computer, and nobody entered its GPU hours.")
    price_id: str | None
    starts_on: date | None
    needs_check: bool = Field(description="Nobody compared this price with its source lately.")
    per_million: Money | None = Field(description="For the mix of tokens of this size.")
    cost: Money | None = Field(description="For 1,000 requests of this size.")
    problem: str | None = Field(description="Why there is no price.")
    next_step: str | None
    not_allowed: str | None = Field(description="Why this model may not get this task.")
    is_cheapest: bool = Field(description="Among those that can answer.")


class SizeView(ContractModel):
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    source: Literal["given", "measured", "example"]
    requests: int = Field(description="How many requests were measured.")


class PriceComparisonView(ContractModel):
    task: str | None
    tasks: list[str]
    on: date
    size: SizeView
    paths: list[PathView] = Field(description="The cheapest first, those without a price last.")
    currencies: list[str] = Field(description="More than one: they cannot be compared.")


class ComparisonQuery(ContractModel):
    task: Annotated[str, Field(max_length=200)] | None = None
    on: date | None = Field(default=None, description="The day whose prices count. Today.")
    input_tokens: Tokens | None = Field(
        default=None, description="With `output_tokens`. Without them, the usual size counts."
    )
    cached_input_tokens: Tokens = 0
    output_tokens: Tokens | None = None

    def size(self) -> Size | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return Size(
            input_tokens=self.input_tokens,
            cached_input_tokens=self.cached_input_tokens,
            output_tokens=self.output_tokens,
        )


@router.get("/prices")
def compare_prices(
    query: Annotated[ComparisonQuery, Query()], service: Service
) -> PriceComparisonView:
    """Compare all ways to an answer for one task, or for every request."""
    found = service.price_paths.compare(query.task, query.on, query.size())
    return PriceComparisonView(
        task=found.task,
        tasks=list(found.tasks),
        on=found.on,
        size=SizeView(
            input_tokens=found.size.input_tokens,
            cached_input_tokens=found.size.cached_input_tokens,
            output_tokens=found.size.output_tokens,
            source=found.size.source.value,
            requests=found.size.requests,
        ),
        paths=[_path_view(path, found.size) for path in found.paths],
        currencies=list(found.currencies),
    )


@router.get("/own-gpus")
def list_own_gpus(service: Service) -> list[OwnGpusView]:
    """List this computer and the models on other GPUs that are paid by the hour."""
    outside = [
        (target.id, target.name, target.price_path)
        for target in service.list_targets()
        if target.price_path is not None
        and is_own_gpu(target.price_path)
        and target.price_path != THIS_COMPUTER
    ]
    return [
        _own_gpus_view(service, *each)
        for each in ((THIS_COMPUTERS_GPUS, None, THIS_COMPUTER), *outside)
    ]


@router.put("/own-gpus/{plan_id}", openapi_extra=logs("router.own_gpus_changed"))
def set_own_gpus(plan_id: str, body: OwnGpuPlan, service: Service) -> OwnGpusView:
    """Say what GPUs cost that are paid by the hour. The router then compares their price for
    tokens with those of other models."""
    service.set_own_gpus(plan_id, GpuPlan(**body.model_dump()))
    return next(view for view in list_own_gpus(service) if view.id == plan_id)


@router.delete(
    "/own-gpus/{plan_id}", status_code=204, openapi_extra=logs("router.own_gpus_removed")
)
def remove_own_gpus(plan_id: str, service: Service) -> Response:
    """Forget the hours. Models on this computer cost nothing extra then."""
    service.set_own_gpus(plan_id, None)
    return Response(status_code=204)


def _own_gpus_view(
    service: RouterService, plan_id: str, name: str | None, path: str
) -> OwnGpusView:
    price = service.targets.gpus.price(plan_id, path)
    return OwnGpusView(
        id=plan_id, name=name, path=path, price=_own_gpu_view(price) if price else None
    )


def _own_gpu_view(price: OwnGpuPrice) -> OwnGpuPriceView:
    plan, hourly, rate = price.plan, price.hourly, price.rate
    return OwnGpuPriceView(
        plan=OwnGpuPlan(
            gpu=plan.gpu,
            gpu_count=plan.gpu_count,
            hours_per_day=plan.hours_per_day,
            tokens_per_day=plan.tokens_per_day,
        ),
        hourly=money_view(hourly.hourly) if hourly else None,
        price_id=hourly.id if hourly else None,
        starts_on=hourly.starts_on if hourly else None,
        per_million=money_view(rate.per_million) if rate else None,
        problem=price.problem,
        next_step=price.next_step,
        is_measured=price.is_measured,
        paid_hours=price.paid_hours,
        tokens=rate.tokens if rate else plan.tokens_per_day,
        days=price.measured.days if price.measured and price.is_measured else 1,
        use_percent=float(price.use * 100) if price.use is not None else None,
        tokens_per_second=price.tokens_per_second,
        per_million_at_full_use=_rate_view(price.full_use),
    )


def _rate_view(rate: OwnGpuRate | None) -> Money | None:
    return money_view(rate.per_million) if rate is not None else None


def _path_view(found: PricedPath, size: Size) -> PathView:
    way = found.way
    own = found.own_gpu
    price = found.price or (own.hourly if own else None)
    return PathView(
        name=found.name,
        model_id=found.model_id,
        kind=found.kind,
        path=found.path,
        path_kind=way.kind.value if way else None,
        provider=way.provider if way else None,
        region=found.region,
        target_id=found.target_id,
        rates=_rates_view(found.price, size) if found.price else None,
        own_gpu=_own_gpu_view(own) if own else None,
        is_free=found.is_free,
        price_id=price.id if price else None,
        starts_on=price.starts_on if price else None,
        needs_check=found.needs_check,
        per_million=money_view(found.per_million),
        cost=money_view(found.cost),
        problem=found.problem,
        next_step=found.next_step,
        not_allowed=found.not_allowed,
        is_cheapest=found.is_cheapest,
    )


def _rates_view(price: TokenPrice, size: Size) -> PathRates:
    rates = price.rates_for(size.input_tokens)

    def money(micros: int) -> Money:
        return Money(amount_micros=micros, currency=price.currency)

    cached = rates.cached_input_micros
    return PathRates(
        input=money(rates.input_micros),
        output=money(rates.output_micros),
        cached_input=money(cached) if cached is not None else None,
        over_input_tokens=rates.over_input_tokens,
    )

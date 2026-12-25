"""Routes for net savings. The app adds `/api/v1/cost` in front of each path."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.contracts.cost import Cost, DeductionKind, NetSaving, RealSaving, SavingState
from nx_engine.contracts.fit import CostBaseline
from nx_engine.contracts.router import DecisionEntry
from nx_engine.core import registry
from nx_engine.core.types import BigInt, ContractModel, Id, Money, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from ..finance.month import Month
from ..names import CostOwner
from ..views import money
from . import files
from .service import MOST_MONTHS, LineInMonth, NetSavings, SavingSum
from .statement import DayResult, MadePart

router = APIRouter()

_CSV: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/csv": {"schema": {"type": "string"}}}, "description": "The file."}
}
_PAGE: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/html": {"schema": {"type": "string"}}}, "description": "The page."}
}


class CostDeduction(ContractModel):
    """One line between the gross and the net saving."""

    kind: DeductionKind
    amount: Money | None = Field(description="Empty when nobody measured it. That is not zero.")
    detail: str


class CostSavingCaveat(ContractModel):
    """Something that a reader of the number has to know."""

    text: str
    real_saving: RealSaving = Field(description="Where the real net saving is, beside the number.")


class CostSaving(ContractModel):
    """What a model line saved in a month. The amounts are rounded, and add up exactly."""

    line: CostOwner
    project: CostOwner | None
    state: SavingState
    reason: str
    next_step: str
    requests: int
    old_cost: Money | None = Field(description="What the model before would have cost.")
    answers_cost: Money | None = Field(
        description="Empty beside a net saving when nobody knows it yet. That is not zero."
    )
    gross: Money | None
    deductions: list[CostDeduction]
    net: Money | None
    is_at_most: bool = Field(description="A cost is missing, so the real net saving is lower.")
    caveats: list[CostSavingCaveat]


class CostSavingSum(ContractModel):
    """The model lines with a number, added up in one currency."""

    lines: int
    old_cost: Money
    answers_cost: Money | None
    gross: Money
    deductions: list[CostDeduction]
    net: Money
    is_at_most: bool


class CostSavingRule(ContractModel):
    """One rule of the method."""

    name: str
    text: str


class CostSavingsMonth(ContractModel):
    """All model lines with costs or requests in a month. A loss comes first."""

    month: str
    label: str
    is_over: bool
    spread_months: int
    lines: list[CostSaving]
    sums: list[CostSavingSum]
    method: list[CostSavingRule]


class CostSavingDay(ContractModel):
    """One day behind the statement, in UTC. The exact amounts add up to it before it is rounded."""

    day: date
    requests: int
    input_tokens: BigInt
    output_tokens: BigInt
    cached_tokens: BigInt | None = Field(description="Empty when the model server does not say.")
    cached_before: BigInt = Field(description="What the model before would have had in its cache.")
    old_cost: Money
    answers_cost: Money | None
    idle_gpus: Money | None
    failed_answers: Money | None
    lost_cache: Money | None


class CostMadePart(ContractModel):
    """The part of an earlier cost that this month carries."""

    kind: DeductionKind
    paid_in: str
    paid_in_label: str
    total: Money
    part: Money
    number: int = Field(description="1 in the month in which it was paid.")
    later: Money = Field(description="What later months still carry.")


class CostSavingBaseline(ContractModel):
    """What the saving is measured against."""

    number: int
    model: str
    path: str
    frozen_at: UtcDatetime
    input_per_million: Money
    cached_input_per_million: Money | None
    output_per_million: Money
    source_url: str | None
    read_on: date


class CostSavingDetails(ContractModel):
    """A statement with the rows behind it."""

    month: str
    label: str
    is_over: bool
    spread_months: int
    saving: CostSaving
    counted_from: date | None
    baseline: CostSavingBaseline | None
    days: list[CostSavingDay]
    made: list[CostMadePart]


class CostFailedRequest(ContractModel):
    """A request that failed or broke off."""

    id: str
    at: UtcDatetime
    result: str
    error_code: str | None
    input_tokens: BigInt | None
    output_tokens: BigInt | None


class CostSpread(ContractModel):
    """Over how many months the cost of making a model is spread."""

    months: int = Field(ge=1, le=MOST_MONTHS)


def _savings() -> NetSavings:
    from ..service import CostService

    cost = registry.get(Cost)
    if not isinstance(cost, CostService):  # these routes exist only while this module is on
        raise TypeError("the ledger is played by a stand-in")
    return cost.net_savings


Service = Annotated[NetSavings, Depends(_savings)]


@router.get("/spread")
def get_spread(savings: Service) -> CostSpread:
    """Return over how many months the cost of making a model is spread."""
    return CostSpread(months=savings.spread())


@router.post("/spread", openapi_extra={"x-audit": ["cost.spread_changed"]})
def set_spread(body: CostSpread, savings: Service) -> CostSpread:
    """Change it for every model line and every month."""
    savings.set_spread(body.months)
    return CostSpread(months=savings.spread())


@router.get("/savings/{month}")
def get_savings(month: str, savings: Service) -> CostSavingsMonth:
    """Return what each model line saved in a month, after everything that it cost."""
    found = savings.of_month(Month.read(month))
    return CostSavingsMonth(
        month=str(found.month),
        label=found.month.words,
        is_over=found.is_over,
        spread_months=found.spread_months,
        lines=[_line(one) for one in found.lines],
        sums=[_sum(total) for total in found.sums],
        method=[
            CostSavingRule(name=name, text=text) for name, text in files.method(found.spread_months)
        ],
    )


@router.get("/savings/{month}/page", response_class=Response, responses=_PAGE)
def get_savings_page(month: str, savings: Service) -> Response:
    """Return the month as a page for finance, with the method on the first page."""
    page = files.page(savings.of_month(Month.read(month)))
    return Response(page.encode(), media_type="text/html; charset=utf-8")


@router.get("/savings/{month}/savings.csv", response_class=Response, responses=_CSV)
def get_savings_file(month: str, savings: Service) -> Response:
    """Return the month as a table, with one row for each line of each statement."""
    table = files.table(savings.of_month(Month.read(month)))
    return Response(table.encode(), media_type="text/csv; charset=utf-8")


@router.get("/savings/{month}/lines/{line_id}")
def get_line_saving(month: str, line_id: Id, savings: Service) -> CostSavingDetails:
    """Return the statement of one model line, and the rows behind each of its amounts."""
    chosen = Month.read(month)
    one = savings.line_in_month(line_id, chosen)
    found = one.found
    currency = found.currency or "USD"
    return CostSavingDetails(
        month=str(chosen),
        label=chosen.words,
        is_over=found.saving.is_over,
        spread_months=savings.spread(),
        saving=_line(one),
        counted_from=found.counted_from,
        baseline=_baseline(found.baseline) if found.baseline else None,
        days=[_day(day, currency) for day in found.days],
        made=[_made(part, currency) for part in found.made],
    )


@router.get("/savings/{month}/lines/{line_id}/failed")
def list_failed_requests(
    month: str,
    line_id: Id,
    savings: Service,
    page: PageQuery,
) -> Page[CostFailedRequest]:
    """List the requests that failed or broke off, as long as the log of the router keeps them."""
    items, cursor = savings.failed_requests(line_id, Month.read(month), page.cursor, page.limit)
    return Page(items=[_failed(entry) for entry in items], next_cursor=cursor)


# --- Between the two ----------------------------------------------------------------------------------


def _optional(amount: pricing.Money | None) -> Money | None:
    return money(amount) if amount is not None else None


def _line(one: LineInMonth) -> CostSaving:
    saving: NetSaving = one.found.saving
    return CostSaving(
        line=one.line,
        project=one.project,
        state=saving.state,
        reason=saving.reason,
        next_step=saving.next_step,
        requests=saving.requests,
        old_cost=_optional(saving.old_cost),
        answers_cost=_optional(saving.answers_cost),
        gross=_optional(saving.gross),
        deductions=[
            CostDeduction(kind=it.kind, amount=_optional(it.amount), detail=it.detail)
            for it in saving.deductions
        ],
        net=_optional(saving.net),
        is_at_most=saving.is_at_most,
        caveats=[
            CostSavingCaveat(text=it.text, real_saving=it.real_saving) for it in saving.caveats
        ],
    )


def _sum(total: SavingSum) -> CostSavingSum:
    return CostSavingSum(
        lines=total.lines,
        old_cost=money(total.old_cost),
        answers_cost=_optional(total.answers_cost),
        gross=money(total.gross),
        deductions=[
            CostDeduction(kind=kind, amount=_optional(amount), detail="")
            for kind, amount in total.deductions
        ],
        net=money(total.net),
        is_at_most=total.is_at_most,
    )


def _day(day: DayResult, currency: str) -> CostSavingDay:
    def amount(picos: int | None) -> Money | None:
        return None if picos is None else money(pricing.Money.from_picos(picos, currency))

    return CostSavingDay(
        day=day.day,
        requests=day.requests,
        input_tokens=day.input_tokens,
        output_tokens=day.output_tokens,
        cached_tokens=day.cached_tokens,
        cached_before=day.cached_before,
        old_cost=money(pricing.Money.from_picos(day.old_cost, currency)),
        answers_cost=amount(day.answers),
        idle_gpus=amount(day.idle),
        failed_answers=amount(day.failed),
        lost_cache=amount(day.lost_cache),
    )


def _made(part: MadePart, currency: str) -> CostMadePart:
    def amount(picos: int) -> Money:
        return money(pricing.Money.from_picos(picos, currency))

    return CostMadePart(
        kind=part.kind,
        paid_in=str(part.paid_in),
        paid_in_label=part.paid_in.words,
        total=amount(part.total),
        part=amount(part.part),
        number=part.number,
        later=amount(part.later),
    )


def _baseline(one: CostBaseline) -> CostSavingBaseline:
    def rate(micros: int) -> Money:
        return Money(amount_micros=micros, currency=one.currency)

    return CostSavingBaseline(
        number=one.number,
        model=one.model,
        path=one.path,
        frozen_at=one.frozen_at,
        input_per_million=rate(one.input_micros),
        cached_input_per_million=None
        if one.cached_input_micros is None
        else rate(one.cached_input_micros),
        output_per_million=rate(one.output_micros),
        source_url=one.source_url,
        read_on=one.read_on,
    )


def _failed(entry: DecisionEntry) -> CostFailedRequest:
    return CostFailedRequest(
        id=entry.id,
        at=entry.at,
        result=entry.result.value,
        error_code=entry.error_code,
        input_tokens=entry.input_tokens,
        output_tokens=entry.output_tokens,
    )

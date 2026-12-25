"""Routes for finance: months, their files, the codes of the customer and the counting rule."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field

from nx_engine.contracts.cost import Cost
from nx_engine.core import registry
from nx_engine.core.errors import AppError
from nx_engine.core.types import ContractModel, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from ..views import CostEntryView, entry_viewer
from . import counting
from .month import Month
from .reports import CodeKind, CostCountingRule, CostMonthReport, CostMonthSummary
from .service import Finance, MonthOpened, digest

router = APIRouter()

_CSV: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/csv": {"schema": {"type": "string"}}}, "description": "The file."}
}


class CostRefusal(ContractModel):
    """Why something cannot be done now, and the next step."""

    detail: str
    next_step: str


class CostMonth(ContractModel):
    """A month in the list."""

    month: str
    label: str
    closed_at: UtcDatetime | None
    summary: CostMonthSummary
    cannot_close: CostRefusal | None = Field(description="Empty when it can be closed now.")


class CostMonthList(ContractModel):
    """Every month from the first cost to now, newest first."""

    items: list[CostMonth]


class CostComparison(ContractModel):
    """The file beside the ledger, in exact amounts: ledger + added late - moved on = file."""

    currency: str
    ledger: str = Field(description="What occurred in the month, by all that is known now.")
    added_late: str = Field(description="From earlier months, after they were closed.")
    moved_on: str = Field(
        description="From this month, after it was closed. It is in a later file."
    )
    file: str
    is_equal: bool


class CostMonthDetails(ContractModel):
    """A month with everything that finance gets, and the proof that it adds up."""

    label: str
    report: CostMonthReport
    comparison: list[CostComparison]
    cannot_close: CostRefusal | None
    costs_file_sha256: str
    lines_file_sha256: str


class CostCode(ContractModel):
    """What the finance system of the customer calls a business unit, cost centre or kind of work."""

    kind: CodeKind
    value: str = Field(max_length=300, description="Empty for what is not assigned.")
    code: str = Field(max_length=300, description="Empty when it has none.")


class CostCodeList(ContractModel):
    """Everything that can have a code."""

    items: list[CostCode]


class CostCountingRuleView(ContractModel):
    """The rule, and what it says in words."""

    rule: CostCountingRule
    text: str


def _finance() -> Finance:
    from ..service import CostService

    cost = registry.get(Cost)
    if not isinstance(cost, CostService):  # these routes exist only while this module is on
        raise TypeError("the ledger is played by a stand-in")
    return cost.finance


Service = Annotated[Finance, Depends(_finance)]


@router.get("/months")
def list_months(finance: Service) -> CostMonthList:
    """List the months, and which one can be closed next."""
    return CostMonthList(
        items=[
            CostMonth(
                month=str(found.month),
                label=found.month.words,
                closed_at=found.closed_at,
                summary=found.summary,
                cannot_close=_refusal(found.cannot_close),
            )
            for found in finance.months()
        ]
    )


@router.get("/months/{month}")
def get_month(month: str, finance: Service) -> CostMonthDetails:
    """Return what finance gets for a month. An open month still changes."""
    return _details(finance.open(Month.read(month)))


@router.post("/months/{month}/close", openapi_extra={"x-audit": ["cost.month_closed"]})
def close_month(month: str, finance: Service) -> CostMonthDetails:
    """Make a month final. Its files never change again, and there is no way back."""
    chosen = Month.read(month)
    finance.close(chosen)
    return _details(finance.open(chosen))


@router.get("/months/{month}/costs.csv", response_class=Response, responses=_CSV)
def get_costs_file(
    month: str,
    finance: Service,
    business_unit: Annotated[
        str | None, Query(description="Only this one. Empty text for what is not assigned.")
    ] = None,
    cost_centre: Annotated[
        str | None, Query(description="Only this one. Empty text for what is not assigned.")
    ] = None,
) -> Response:
    """Return the costs of a month as a file for the finance system."""
    wanted = {"business_unit": business_unit, "cost_centre": cost_centre}
    return _file(
        finance.costs_file(
            Month.read(month), {name: value for name, value in wanted.items() if value is not None}
        )
    )


@router.get("/months/{month}/lines.csv", response_class=Response, responses=_CSV)
def get_lines_file(month: str, finance: Service) -> Response:
    """Return which model lines, retrains and experiments count towards the price, and why."""
    return _file(finance.lines_file(Month.read(month)))


@router.get("/months/{month}/late-costs")
def list_late_costs(month: str, finance: Service, page: PageQuery) -> Page[CostEntryView]:
    """List the costs and corrections of earlier, closed months that are in this one."""
    found = finance.late_entries(Month.read(month), page.cursor, page.limit)
    show = entry_viewer()
    return Page(items=[show(entry) for entry in found.items], next_cursor=found.next_cursor)


@router.get("/codes")
def list_codes(finance: Service) -> CostCodeList:
    """List the business units, cost centres and kinds of work with the codes of the customer."""
    return CostCodeList(
        items=[CostCode(kind=kind, value=value, code=code) for kind, value, code in finance.codes()]
    )


@router.post("/codes", status_code=204, openapi_extra={"x-audit": ["cost.code_changed"]})
def set_code(body: CostCode, finance: Service) -> None:
    """Set one code, or take it away with an empty text. Closed months keep their codes."""
    finance.set_code(body.kind, body.value, body.code)


@router.get("/counting-rule")
def get_counting_rule(finance: Service) -> CostCountingRuleView:
    """Return the rule that says what counts towards the price."""
    rule = finance.rule()
    return CostCountingRuleView(rule=rule, text=counting.in_words(rule))


@router.post("/counting-rule", openapi_extra={"x-audit": ["cost.counting_rule_changed"]})
def set_counting_rule(body: CostCountingRule, finance: Service) -> CostCountingRuleView:
    """Change the rule for every month that is still open."""
    rule = finance.set_rule(body)
    return CostCountingRuleView(rule=rule, text=counting.in_words(rule))


def _details(opened: MonthOpened) -> CostMonthDetails:
    return CostMonthDetails(
        label=opened.month.words,
        report=opened.report,
        comparison=[
            CostComparison(
                currency=found.currency,
                ledger=f"{found.ledger:f}",
                added_late=f"{found.added_late:f}",
                moved_on=f"{found.moved_on:f}",
                file=f"{found.file:f}",
                is_equal=found.is_equal,
            )
            for found in opened.comparison
        ],
        cannot_close=_refusal(opened.cannot_close),
        costs_file_sha256=digest(opened.costs_file),
        lines_file_sha256=digest(opened.lines_file),
    )


def _refusal(error: AppError | None) -> CostRefusal | None:
    if error is None:
        return None
    return CostRefusal(detail=error.detail, next_step=error.next_step or "")


def _file(text: str) -> Response:
    return Response(text.encode(), media_type="text/csv; charset=utf-8")

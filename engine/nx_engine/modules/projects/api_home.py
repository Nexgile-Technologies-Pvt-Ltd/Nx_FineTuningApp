"""Routes of the home screen: tokens, cost, share on tuned models and savings of a period."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.contracts.projects import Stage, StageState
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import BigInt, ContractModel, Id, Money, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from . import home, value_file
from .home import LineState, Names
from .periods import Period, PeriodKind, read_zone
from .pipeline import StageReport
from .service import current
from .value import Baseline, PriceSpan, Rate, RowKey, Sums, Value, ValueSettings, Wanted
from .value_words import notes_of

router = APIRouter(prefix="/home")

Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
_CSV: dict[int | str, dict[str, Any]] = {
    200: {"description": "A file for a spreadsheet.", "content": {"text/csv": {}}}
}


# --- What people choose ----------------------------------------------------------------------------


class HomeBaseline(ContractModel):
    """The model that the savings are measured against, and the way of buying it."""

    model: str = Field(min_length=1, max_length=300)
    path: str = Field(min_length=1, max_length=300, description="As in the price book.")


class HomeRate(ContractModel):
    """One unit of a currency in the currency of the report."""

    currency: Currency
    rate: str = Field(max_length=40, description="An exact number as text, such as `1.08`.")
    read_on: date


class HomeSettings(ContractModel):
    """How this workspace measures what its models are worth."""

    baseline: HomeBaseline | None = None
    currency: Currency | None = Field(
        default=None, description="Costs with a rate are shown in this currency."
    )
    rates: list[HomeRate] = Field(default_factory=list, max_length=50)


# --- What the period was worth ---------------------------------------------------------------------


class HomePeriod(ContractModel):
    kind: PeriodKind
    first_day: date
    last_day: date
    start: UtcDatetime
    end: UtcDatetime = Field(description="Not included.")
    time_zone: str
    is_running: bool
    day_before: date = Field(description="A day in the period before.")
    day_after: date | None = Field(description="A day in the next period. Empty when it is ahead.")


class HomeSums(ContractModel):
    """Sums over requests and GPU hours. Amounts are rounded here and nowhere before."""

    requests: int
    failed: int
    input_tokens: BigInt
    cached_input_tokens: BigInt
    output_tokens: BigInt
    gpu_seconds: BigInt
    paid: list[Money] = Field(description="One for each currency. Empty when all of it was free.")
    requests_without_price: int
    compared: int = Field(description="The requests in the saving.")
    would_cost: Money | None = Field(description="The compared requests with the baseline.")
    did_cost: Money | None = Field(description="The compared requests and the GPU hours.")
    saving: Money | None = Field(description="Below zero when the baseline was cheaper.")


class HomeRow(ContractModel):
    """One model that answered for one model line, or one GPU."""

    id: str
    kind: Literal["tuned", "open", "frontier", "gpu", "none"]
    model: str | None
    target_id: str | None
    project_id: str | None
    project: str | None
    line_id: str | None
    line: str | None
    sums: HomeSums


class HomeStep(ContractModel):
    """One day of a week or month, or one week of a quarter."""

    first_day: date
    last_day: date
    start: UtcDatetime
    end: UtcDatetime
    sums: HomeSums


class HomePrice(ContractModel):
    """A price of the baseline, and from when to when it was used here."""

    used_from: UtcDatetime
    used_until: UtcDatetime
    price_id: str | None
    input: Money | None = Field(description="For 1M tokens.")
    output: Money | None = Field(description="For 1M tokens.")
    starts_on: date | None
    read_on: date | None
    source_url: str | None
    source_note: str
    needs_check: bool
    problem: str = Field(description="Why there is no price. Empty when there is one.")


class HomeNote(ContractModel):
    """Something that the figures leave out."""

    code: str
    about: Literal["cost", "saving"]
    text: str
    next_step: str | None


class HomeValue(ContractModel):
    """What the traffic of a period cost, and what the baseline would have cost."""

    period: HomePeriod
    settings: HomeSettings
    includes_tests: bool
    is_sample_data: bool
    no_traffic_because: str | None = Field(description="Set when no router can count requests.")
    total: HomeSums
    paid_in_one: Money | None = Field(description="All costs in one currency, with your rates.")
    tuned_requests: int
    routed_requests: int = Field(description="The requests that a model got.")
    prices: list[HomePrice] = Field(description="The prices of the baseline in this period.")
    rows: list[HomeRow] = Field(description="Every figure is the sum of these.")
    steps: list[HomeStep]
    notes: list[HomeNote]


class HomeStage(ContractModel):
    """A stage of a model line, for the list on the home screen."""

    stage: Stage
    title: str
    state: StageState
    reason: str
    next_step: str | None
    screen_path: str | None


class HomeLine(ContractModel):
    """How one model line stands."""

    line_id: Id
    name: str
    project_id: Id
    project: str
    now: HomeStage = Field(description="The stage that runs, or the last one that is done.")
    attention: list[HomeStage] = Field(description="The most urgent first.")


def _wanted(
    period: PeriodKind = PeriodKind.MONTH,
    day: Annotated[date | None, Query(description="Any day of the period. Empty for now.")] = None,
    time_zone: Annotated[str, Query(max_length=100, examples=["Europe/Berlin"])] = "UTC",
    project_id: Id | None = None,
    line_id: Id | None = None,
    include_tests: bool = False,
    step: Annotated[date | None, Query(description="Only the day or week with this day.")] = None,
) -> Wanted:
    zone = read_zone(time_zone)
    # Someone who opens the practice project sees its figures. The others never do.
    practice = home.practice() if project_id is None and line_id is None else home.NO_PRACTICE
    return Wanted(
        period=Period.of(period, day or datetime.now(zone).date(), zone),
        settings=home.read_settings(),
        project_id=project_id,
        line_id=line_id,
        include_tests=include_tests,
        step=step,
        without_projects=practice.projects,
        without_lines=practice.lines,
    )


WantedQuery = Annotated[Wanted, Depends(_wanted)]


@router.get("/value")
def get_value(wanted: WantedQuery) -> HomeValue:
    """Add up tokens and costs, and compare them with the baseline."""
    value, missing = home.value_of(wanted)
    return _value(value, missing, wanted.include_tests)


@router.get("/value.csv", response_class=Response, responses=_CSV)
def get_value_file(wanted: WantedQuery) -> Response:
    """Return the same figures as a file, with the period, the baseline and the time zone."""
    value, _ = home.value_of(wanted)
    text = value_file.write(
        value,
        home.names(current()),
        include_tests=wanted.include_tests,
        made_up=home.made_up(),
    )
    return Response(text.encode("utf-8-sig"), media_type="text/csv; charset=utf-8")


@router.get("/lines")
def list_home_lines(page: PageQuery, project_id: Id | None = None) -> Page[HomeLine]:
    """List how each model line stands and what needs attention, the newest line first."""
    found = home.lines(current(), page, project_id)
    return Page(items=[_line(one) for one in found.items], next_cursor=found.next_cursor)


@router.get("/settings")
def get_home_settings() -> HomeSettings:
    """Return the baseline and the currency that this workspace has chosen."""
    return _settings(home.read_settings())


@router.put("/settings", openapi_extra={"x-audit": ["projects.home_changed"]})
def change_home_settings(body: HomeSettings) -> HomeSettings:
    """Choose the baseline, the currency and the rates. Only the savings and sums change."""
    baseline = body.baseline
    return _settings(
        home.save_settings(
            ValueSettings(
                baseline=Baseline(model=baseline.model.strip(), path=baseline.path.strip())
                if baseline
                else None,
                currency=body.currency,
                rates={
                    said.currency: Rate(rate=home.read_rate(said.rate), read_on=said.read_on)
                    for said in body.rates
                },
            )
        )
    )


# --- Data to views ---------------------------------------------------------------------------------


def _settings(found: ValueSettings) -> HomeSettings:
    return HomeSettings(
        baseline=HomeBaseline(model=found.baseline.model, path=found.baseline.path)
        if found.baseline
        else None,
        currency=found.currency,
        rates=[
            HomeRate(currency=code, rate=f"{said.rate:f}", read_on=said.read_on)
            for code, said in sorted(found.rates.items())
        ],
    )


def _value(value: Value, missing: NotAvailableError | None, tests: bool) -> HomeValue:
    names = home.names(current())
    days = value.period.days
    return HomeValue(
        period=HomePeriod(
            kind=value.period.kind,
            first_day=days.first,
            last_day=days.last,
            start=days.start,
            end=days.end,
            time_zone=days.zone.key,
            is_running=value.is_running,
            day_before=value.period.before,
            day_after=None if value.is_running else days.after,
        ),
        settings=_settings(value.settings),
        includes_tests=tests,
        is_sample_data=home.made_up(),
        no_traffic_because=missing.detail if missing is not None else None,
        total=_sums(value.total, value.currency),
        paid_in_one=_money(value.paid_in_one()),
        tuned_requests=value.tuned_requests,
        routed_requests=value.routed_requests,
        prices=[_price(span) for span in value.prices],
        rows=[_row(key, sums, value.currency, names) for key, sums in value.rows.items()],
        steps=[
            HomeStep(
                first_day=step.first,
                last_day=step.last,
                start=step.start,
                end=step.end,
                sums=_sums(sums, value.currency),
            )
            for step, sums in value.steps
        ],
        notes=[
            HomeNote(code=it.code, about=it.about, text=it.text, next_step=it.next_step)
            for it in notes_of(value)
        ],
    )


def _sums(sums: Sums, currency: str | None) -> HomeSums:
    def picos(amount: int) -> Money | None:
        if currency is None or not sums.is_compared:
            return None
        return _money(pricing.Money.from_picos(amount, currency))

    return HomeSums(
        requests=sums.requests,
        failed=sums.failed,
        input_tokens=sums.input_tokens,
        cached_input_tokens=sums.cached_input_tokens,
        output_tokens=sums.output_tokens,
        gpu_seconds=sums.gpu_seconds,
        paid=[
            Money(amount_micros=it.rounded().micros, currency=it.currency) for it in sums.amounts()
        ],
        requests_without_price=sums.requests_without_price,
        compared=sums.compared,
        would_cost=picos(sums.would_cost),
        did_cost=picos(sums.did_cost),
        saving=picos(sums.saving),
    )


def _money(amount: pricing.Money | None) -> Money | None:
    if amount is None:
        return None
    return Money(amount_micros=amount.rounded().micros, currency=amount.currency)


def _row(key: RowKey, sums: Sums, currency: str | None, names: Names) -> HomeRow:
    project_id = key.project_id or (names.project_of(key.line_id) if key.line_id else None)
    parts = (key.project_id, key.line_id, key.target_id, key.kind, key.is_gpu)
    model = None
    if key.target_id is not None:
        model = key.target_id if key.is_gpu else names.model(key.target_id)
    return HomeRow(
        id="|".join(str(part or "") for part in parts),
        kind="gpu" if key.is_gpu else key.kind.value if key.kind else "none",
        model=model,
        target_id=key.target_id,
        project_id=project_id,
        project=names.project(project_id) if project_id else None,
        line_id=key.line_id,
        line=names.line(key.line_id) if key.line_id else None,
        sums=_sums(sums, currency),
    )


def _price(span: PriceSpan) -> HomePrice:
    price = span.price
    rate = price.rates[0] if price else None
    return HomePrice(
        used_from=span.start,
        used_until=span.end,
        price_id=price.id if price else None,
        input=Money(amount_micros=rate.input_micros, currency=price.currency)
        if price and rate
        else None,
        output=Money(amount_micros=rate.output_micros, currency=price.currency)
        if price and rate
        else None,
        starts_on=price.starts_on if price else None,
        read_on=price.read_on if price else None,
        source_url=price.source_url if price else None,
        source_note=price.source_note if price else "",
        needs_check=span.needs_check,
        problem="" if price else span.reason,
    )


def _stage(report: StageReport) -> HomeStage:
    status = report.status
    return HomeStage(
        stage=status.stage,
        title=report.title,
        state=status.state,
        reason=status.reason,
        next_step=status.next_step,
        screen_path=status.screen_path,
    )


def _line(state: LineState) -> HomeLine:
    return HomeLine(
        line_id=state.line_id,
        name=state.name,
        project_id=state.project_id,
        project=state.project_name,
        now=_stage(state.now),
        attention=[_stage(one) for one in state.attention],
    )

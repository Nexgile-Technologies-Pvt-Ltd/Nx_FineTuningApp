"""Routes of the price book. The app adds `/api/v1/pricing` in front of each path."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.pricing import (
    GpuPrice,
    PathKind,
    PriceAnswer,
    PriceStatus,
    Pricing,
    TokenMix,
    TokenRates,
    decimal_to_micros,
    own_gpu_rate,
)
from nx_engine.core import registry
from nx_engine.core.types import BigInt, ContractModel, Id, Money, Page, UtcDatetime, utc_now
from nx_engine.core.web import PageQuery

from . import importer
from .importer import RowState
from .service import AnyPrice, BookEntry, NewPrice, PriceBook, describe

router = APIRouter()

Amount = Annotated[
    str,
    Field(
        max_length=40,
        description="An exact amount as text, such as `4.29`. At most six decimal places.",
    ),
]


# --- What goes out ------------------------------------------------------------------------------------


class RateView(ContractModel):
    """Rates for 1M tokens, for prompts longer than `over_input_tokens`."""

    input: Money
    output: Money
    cached_input: Money | None
    cache_write: Money | None
    over_input_tokens: BigInt


class PriceView(ContractModel):
    """One price, for the tokens of a model or for one hour of a GPU."""

    id: Id
    kind: Literal["token", "gpu"]
    item: str = Field(description="The model or the GPU.")
    path: str = Field(description="The way of buying: `kind:provider` or `kind:provider:region`.")
    path_kind: PathKind
    provider: str
    region: str | None
    currency: str
    starts_on: date
    read_on: date
    source_url: str | None
    source_note: str
    built_in: bool
    replaces: Id | None
    rates: list[RateView]
    hourly: Money | None
    summary: str = Field(description="The price in a few words.")


class PriceEntryView(ContractModel):
    """A price with its place in the price book."""

    price: PriceView
    created_at: UtcDatetime
    withdrawn_at: UtcDatetime | None
    withdrawn_because: str | None
    needs_check: bool = Field(description="Nobody compared it with its source for 90 days.")


class SameDayView(ContractModel):
    """The price that a new one would clash with."""

    price: PriceView | None


class BlendedView(ContractModel):
    """The blended price for 1M tokens, or why there is none."""

    status: PriceStatus
    reason: str
    next_step: str
    needs_check: bool
    price: PriceView | None
    per_million: Money | None
    used: list[str] = Field(description="Which rates the calculation used, in plain words.")


class OwnGpuView(ContractModel):
    """What 1M tokens cost on own GPUs, or why this is not known."""

    status: PriceStatus
    reason: str
    next_step: str
    needs_check: bool
    price: PriceView | None
    total: Money | None = Field(description="The cost of all the hours.")
    per_million: Money | None
    assumptions: str


class ImportRowView(ContractModel):
    """What the import would do with one price of the file."""

    lines: list[int]
    state: RowState
    item: str
    summary: str
    problem: str
    next_step: str
    existing: PriceView | None


class ImportPreview(ContractModel):
    """What the import would do. Nothing is saved yet."""

    rows: list[ImportRowView]


class ImportResult(ContractModel):
    """The prices that the import saved."""

    saved: int


class ImportTemplate(ContractModel):
    """An empty file with the right columns."""

    file_name: str
    text: str


# --- What comes in ------------------------------------------------------------------------------------


class RateInput(ContractModel):
    """Rates for 1M tokens."""

    input: Amount
    output: Amount
    cached_input: Amount | None = None
    cache_write: Amount | None = None
    over_input_tokens: BigInt = 0


class PriceInput(ContractModel):
    """A new price. Fill in either `rates` or `hourly`."""

    item: str = Field(max_length=300)
    path: str = Field(max_length=200)
    currency: str = Field(max_length=3)
    starts_on: date
    read_on: date
    source_url: str | None = Field(default=None, max_length=2000)
    source_note: str = Field(default="", max_length=2000)
    rates: list[RateInput] = Field(default=[], max_length=20)
    hourly: Amount | None = None
    replace_id: Id | None = Field(
        default=None, description="The price that this one replaces. It then needs a reason."
    )
    reason: str = Field(default="", max_length=1000)


class ConfirmInput(ContractModel):
    """The day on which somebody compared the price with its source."""

    read_on: date


class WithdrawInput(ContractModel):
    """Why the price must not count any more."""

    reason: str = Field(max_length=1000)


class ImportInput(ContractModel):
    """A CSV file as text."""

    text: str = Field(max_length=5_000_000)
    replace_lines: list[int] = Field(
        default=[], description="The first line of each price that replaces the one in the book."
    )
    reason: str = Field(default="", max_length=1000)


# --- Routes -------------------------------------------------------------------------------------------


@router.get("/prices")
def list_prices(
    page: PageQuery,
    text: Annotated[str, Query(max_length=300)] = "",
    withdrawn: bool = False,
) -> Page[PriceEntryView]:
    """List the prices by model or GPU. Prices that no longer count only with `withdrawn=true`."""
    found = _book().entries(page, text=text, withdrawn=withdrawn)
    return Page(items=[_entry(entry) for entry in found.items], next_cursor=found.next_cursor)


@router.post("/prices", status_code=201)
def add_price(body: PriceInput) -> PriceView:
    """Save a price. When another price starts on the same day, the answer is `409`."""
    return _price(
        _book().add(
            NewPrice(
                item=body.item,
                path=body.path,
                currency=body.currency,
                starts_on=body.starts_on,
                read_on=body.read_on,
                source_url=body.source_url or None,
                source_note=body.source_note,
                rates=tuple(_rates(rate) for rate in body.rates),
                hourly_micros=_micros(body.hourly),
            ),
            replace_id=body.replace_id,
            reason=body.reason,
        )
    )


@router.get("/same-day")
def get_same_day_price(
    item: str, path: str, starts_on: date, kind: Literal["token", "gpu"]
) -> SameDayView:
    """Return the price that counts for this item and starts on the same day, if there is one."""
    found = _book().same_day(kind, item, path, starts_on)
    return SameDayView(price=_price(found) if found else None)


@router.get("/prices/{price_id}")
def get_price(price_id: Id) -> PriceEntryView:
    """Return one price, also when it no longer counts."""
    return _entry(_book().entry(price_id))


@router.post("/prices/{price_id}/confirm")
def confirm_price(price_id: Id, body: ConfirmInput) -> PriceView:
    """Say that the price still agrees with its source."""
    return _price(_book().confirm(price_id, body.read_on))


@router.post("/prices/{price_id}/withdraw")
def withdraw_price(price_id: Id, body: WithdrawInput) -> PriceView:
    """Take a wrong price out of use. It stays in the book with the reason."""
    return _price(_book().withdraw(price_id, body.reason))


@router.get("/blended")
def get_blended(
    model: str,
    path: str,
    input_share: Decimal,
    output_share: Decimal,
    on: date | None = None,
    cached_share_of_input: Decimal = Decimal(0),
    typical_input_tokens: int | None = None,
    currency: str | None = None,
) -> BlendedView:
    """Return input share × input rate + output share × output rate, for 1M tokens."""
    mix = TokenMix(input_share, output_share, cached_share_of_input, typical_input_tokens)
    answer, blended = _book().blended(model, path, _at(on), mix, currency)
    return BlendedView(
        **_answer(answer),
        per_million=_money(blended.per_million.micros, blended.currency) if blended else None,
        used=list(blended.used) if blended else [],
    )


@router.get("/own-gpu")
def get_own_gpu_rate(
    gpu: str,
    path: str,
    gpu_count: Annotated[int, Query(ge=1, le=10_000)],
    hours: Annotated[Decimal, Query(gt=0, le=1_000_000)],
    tokens: Annotated[int, Query(ge=1)],
    on: date | None = None,
) -> OwnGpuView:
    """Return what 1M tokens cost on own GPUs, from paid hours and tokens."""
    answer = _book().gpu_price(gpu, path, _at(on))
    rate = own_gpu_rate(answer.price, gpu_count, hours, tokens) if answer.price else None
    total = round(hours * gpu_count * answer.price.hourly_micros) if answer.price else None
    return OwnGpuView(
        **_answer(answer),
        total=_money(total, rate.currency) if rate else None,
        per_million=_money(rate.per_million.micros, rate.currency) if rate else None,
        assumptions=rate.assumptions if rate else "",
    )


@router.get("/import-template")
def get_import_template() -> ImportTemplate:
    """Return an empty CSV file with the right columns."""
    return ImportTemplate(file_name="prices.csv", text=importer.template())


@router.post("/import-preview")
def preview_import(body: ImportInput) -> ImportPreview:
    """Show what an import would do. Nothing is saved."""
    rows = importer.preview(_book(), body.text, utc_now().date())
    return ImportPreview(
        rows=[
            ImportRowView(
                lines=list(row.lines),
                state=row.state,
                item=row.item,
                summary=row.summary,
                problem=row.problem,
                next_step=row.next_step,
                existing=_price(row.existing) if row.existing else None,
            )
            for row in rows
        ]
    )


@router.post("/imports", status_code=201)
def import_prices(body: ImportInput) -> ImportResult:
    """Import all prices of the file, or none of them."""
    saved = importer.run(
        _book(), body.text, utc_now().date(), frozenset(body.replace_lines), body.reason
    )
    return ImportResult(saved=len(saved))


# --- Between the two ----------------------------------------------------------------------------------


def _book() -> PriceBook:
    book = registry.get(Pricing)
    if not isinstance(book, PriceBook):  # these routes exist only while this module is on
        raise TypeError("the price book is played by a stand-in")
    return book


def _at(on: date | None) -> datetime:
    return datetime.combine(on, time(), UTC) if on else utc_now()


def _money(micros: int | None, currency: str) -> Money | None:
    return None if micros is None else Money(amount_micros=micros, currency=currency)


def _micros(amount: str | None) -> int | None:
    return None if amount is None or not amount.strip() else decimal_to_micros(amount)


def _rates(rate: RateInput) -> TokenRates:
    return TokenRates(
        input_micros=decimal_to_micros(rate.input),
        output_micros=decimal_to_micros(rate.output),
        cached_input_micros=_micros(rate.cached_input),
        cache_write_micros=_micros(rate.cache_write),
        over_input_tokens=rate.over_input_tokens,
    )


def _price(price: AnyPrice) -> PriceView:
    return PriceView(
        id=price.id,
        kind="gpu" if isinstance(price, GpuPrice) else "token",
        item=price.gpu if isinstance(price, GpuPrice) else price.model,
        path=str(price.path),
        path_kind=price.path.kind,
        provider=price.path.provider,
        region=price.path.region,
        currency=price.currency,
        starts_on=price.starts_on,
        read_on=price.read_on,
        source_url=price.source_url,
        source_note=price.source_note,
        built_in=price.built_in,
        replaces=price.replaces,
        rates=[]
        if isinstance(price, GpuPrice)
        else [_rate(r, price.currency) for r in price.rates],
        hourly=_money(price.hourly_micros, price.currency) if isinstance(price, GpuPrice) else None,
        summary=describe(price),
    )


def _rate(rate: TokenRates, currency: str) -> RateView:
    return RateView(
        input=Money(amount_micros=rate.input_micros, currency=currency),
        output=Money(amount_micros=rate.output_micros, currency=currency),
        cached_input=_money(rate.cached_input_micros, currency),
        cache_write=_money(rate.cache_write_micros, currency),
        over_input_tokens=rate.over_input_tokens,
    )


def _entry(entry: BookEntry) -> PriceEntryView:
    return PriceEntryView(
        price=_price(entry.price),
        created_at=entry.created_at,
        withdrawn_at=entry.withdrawn_at,
        withdrawn_because=entry.withdrawn_because,
        needs_check=entry.needs_check,
    )


def _answer[P: AnyPrice](answer: PriceAnswer[P]) -> dict[str, Any]:
    return {
        "status": answer.status,
        "reason": answer.reason,
        "next_step": answer.next_step,
        "needs_check": answer.needs_check,
        "price": _price(answer.price) if answer.price else None,
    }

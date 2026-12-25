"""What the figures leave out, in plain words. The screen and the exported file say the same."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import ModelKind

from .value import LeftOut, Value


@dataclass(frozen=True, slots=True, kw_only=True)
class ValueNote:
    code: str
    about: Literal["cost", "saving"]
    """The figure that it belongs to."""
    text: str
    next_step: str | None = None


def notes_of(value: Value) -> list[ValueNote]:
    return [*_about_cost(value), *_about_saving(value)]


def _about_cost(value: Value) -> Iterator[ValueNote]:
    total = value.total
    if count := total.requests_without_price:
        yield ValueNote(
            code="no_price",
            about="cost",
            text=f"{_requests(count)} without a known price. "
            f"{'Its' if count == 1 else 'Their'} cost is missing here.",
            next_step="Add the price in the price book. The cost then appears by itself.",
        )
    if count := total.left_out[LeftOut.NO_TOKENS]:
        yield ValueNote(
            code="no_tokens",
            about="cost",
            text=f"{_requests(count)} without a token count, for example because no model answered.",
        )
    if total.gpu_entries_without_price:
        yield ValueNote(
            code="gpu_without_price",
            about="cost",
            text="Some GPU hours have no known price. Their cost is missing here.",
            next_step="Add the hourly price of the GPU in the price book.",
        )
    if value.tuned_requests and not total.gpu_seconds:
        yield ValueNote(
            code="no_gpu_hours",
            about="cost",
            text="No hours are recorded for the GPUs that run the tuned models. "
            "So their cost is missing here, and the saving looks higher than it is.",
        )
    elif free := _free_gpu_seconds(value):
        yield ValueNote(
            code="gpu_free",
            about="cost",
            text=f"{free / 3600:,.1f} GPU hours count as free, because their GPU has no price.",
            next_step="Add its hourly price in the price book, if you want to see what it costs.",
        )
    if len(total.amounts()) > 1 and value.paid_in_one() is None:
        yield ValueNote(
            code="several_currencies",
            about="cost",
            text="The costs are in several currencies, and they are not added up.",
            next_step="Set a rate and its date to see one sum.",
        )


def _free_gpu_seconds(value: Value) -> int:
    return sum(
        sums.gpu_seconds
        for key, sums in value.rows.items()
        if key.is_gpu and not sums.amounts() and not sums.gpu_entries_without_price
    )


def _about_saving(value: Value) -> Iterator[ValueNote]:
    total = value.total
    if value.settings.baseline is None:
        return
    for span in value.prices:
        if span.price is None:
            yield ValueNote(
                code="no_baseline_price",
                about="saving",
                text=f"{span.reason} {_count(total.left_out[LeftOut.NO_BASELINE_PRICE])} "
                "cannot be compared.",
                next_step=span.next_step or None,
            )
            break
    if any(span.price is not None and len(span.price.rates) > 1 for span in value.prices):
        yield ValueNote(
            code="average_length",
            about="saving",
            text="The price of the baseline rises with the length of a request. "
            "The average length of each row on each day decides which rate counts.",
        )
    if any(span.needs_check for span in value.prices):
        yield ValueNote(
            code="check_price",
            about="saving",
            text="Nobody has compared the price of the baseline with its source for 90 days.",
            next_step="Open the price book and check it.",
        )
    if count := total.left_out[LeftOut.OTHER_CURRENCY]:
        yield ValueNote(
            code="other_currency",
            about="saving",
            text=f"{_requests(count)} paid in another currency than {value.currency}. "
            f"{'It is' if count == 1 else 'They are'} not compared.",
            next_step="Set a rate and its date, and the saving includes this cost.",
        )
    for currency, picos in sorted(total.gpu_left_out.items()):
        yield ValueNote(
            code="gpu_other_currency",
            about="saving",
            text=f"GPU hours for {Money.from_picos(picos, currency).show()} are not in the saving, "
            f"because they are not in {value.currency}.",
            next_step="Set a rate and its date to include them.",
        )


def _count(count: int) -> str:
    return "1 request" if count == 1 else f"{count:,} requests"


def _requests(count: int) -> str:
    return f"{_count(count)} {'is' if count == 1 else 'are'}"


KIND_WORDS = {
    ModelKind.TUNED: "tuned model",
    ModelKind.OPEN: "open model",
    ModelKind.FRONTIER: "frontier model",
    None: "no model",
}

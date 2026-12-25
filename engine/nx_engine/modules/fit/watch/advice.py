"""Does a tuned model that is live still pay? (FIT-14)

The app only recommends. It never changes a version, a route or a server by itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from fractions import Fraction

from pydantic import Field

from nx_engine.contracts.fit import Override, OverrideReason
from nx_engine.contracts.pricing import round_half_even
from nx_engine.core.types import ContractModel, Money

from ..estimate import words
from ..estimate.payback import MILLION, FitCaseName
from ..estimate.result import FitEstimateResult, FitPrice
from ..overrides import REASON_WORDS
from ..rivals.result import FitRival


class FitKeepOutcome(StrEnum):
    KEEP = "keep"  # it costs no more than the cheapest way without it
    RETIRE = "retire"
    KEEP_FOR_REASON = "keep_for_reason"  # it costs more, and money was not why somebody wanted it
    UNKNOWN = "unknown"  # a number is missing


class FitCostLine(ContractModel):
    """One way to do the work, for a month."""

    name: str
    how: str = Field(description="The calculation in words.")
    amount: Money
    source_url: str | None = None
    read_on: date | None = None


class FitAdvice(ContractModel):
    """Whether to go on with the tuned model that is live, with the calculation."""

    outcome: FitKeepOutcome
    version_id: str
    version_name: str
    headline: str
    detail: str
    next_step: str
    volume: str = Field(description="The volume of the calculation, and where it comes from.")
    tuned: FitCostLine | None
    others: list[FitCostLine] = Field(description="The cheapest one first.")
    difference: Money | None = Field(
        description="What the tuned model costs more in a month than the cheapest other way. "
        "Below zero, it saves."
    )
    notes: list[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class Live:
    """The version that answers real users now."""

    version_id: str
    name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Given:
    live: Live
    running: FitEstimateResult | None
    """Today's numbers without any one-time cost, because retiring brings none of it back."""
    serving: str
    """The GPUs in words."""
    volume: int | None
    volume_note: str
    rivals: Sequence[FitRival]
    override: Override | None
    """The newest one of the line that no person has ended."""
    today: date


def advise(given: Given) -> FitAdvice:
    result = given.running
    cases = result.cases if result else []
    case = next((one for one in cases if one.name is FitCaseName.EXPECTED), None)
    if result is None or case is None or result.replaced_price is None:
        return _unknown(given)
    price, currency = result.replaced_price, result.currency
    tuned = FitCostLine(
        name=given.live.name,
        how=given.serving,
        amount=case.serving_per_month,
        source_url=result.gpu_price.source_url if result.gpu_price else None,
        read_on=result.gpu_price.read_on if result.gpu_price else None,
    )
    replaced = _line(
        price.text.split(",")[0], price, case.replaced_per_month, "It did this work before."
    )
    pays_from = {replaced.name: result.break_even}
    others = [replaced]
    for rival in given.rivals:
        micros = round_half_even(Fraction(rival.price.amount.amount_micros * case.volume, MILLION))
        amount = Money(amount_micros=micros, currency=currency)
        if rival.price.price_id != price.price_id:
            why = f"It passes the test: {rival.tested}."
            others.append(_line(rival.name, rival.price, amount, why))
            pays_from[rival.name] = rival.break_even
    others.sort(key=lambda one: (one.amount.amount_micros, one.name))
    cheapest = others[0]
    difference = tuned.amount.amount_micros - cheapest.amount.amount_micros

    def say(outcome: FitKeepOutcome, headline: str, detail: str, next_step: str) -> FitAdvice:
        return FitAdvice(
            outcome=outcome,
            version_id=given.live.version_id,
            version_name=given.live.name,
            headline=headline,
            detail=detail,
            next_step=next_step,
            volume=_volume(given),
            tuned=tuned,
            others=others,
            difference=Money(amount_micros=difference, currency=currency),
            notes=_notes(result),
        )

    size = words.money(abs(difference), currency)
    if difference <= 0:
        return say(
            FitKeepOutcome.KEEP,
            "The tuned model still pays"
            if difference
            else "The tuned model costs the same as the cheapest other way",
            f"It costs {size} a month less than {cheapest.name}." if difference else "",
            "Nothing has to be done.",
        )
    detail = f"Serving it costs {size} a month more than sending the work to {cheapest.name}."
    if needed := pays_from[cheapest.name]:
        detail += (
            " No volume would change that."
            if needed.tokens is None
            else f" It would pay from {words.tokens(needed.tokens)} tokens a month."
        )
    kept = given.override
    if kept is not None and kept.kind is not OverrideReason.COST:
        ended = kept.closed_at is not None or kept.ends_on < given.today
        return say(
            FitKeepOutcome.KEEP_FOR_REASON,
            f"The tuned model costs more, and {REASON_WORDS[kept.kind]} is the reason to have it",
            f"{detail} {kept.approver} wrote on {kept.created_at.date()}: “{kept.reason}”",
            (
                f"That approval has ended. Ask {kept.approver} whether the reason still holds."
                if ended
                else "Nothing has to be done while the reason holds."
            ),
        )
    if kept is not None:
        detail += (
            f" {kept.approver} expected other numbers on {kept.created_at.date()}: “{kept.reason}”"
        )
    return say(
        FitKeepOutcome.RETIRE,
        "The tuned model no longer pays",
        detail,
        f"Test {cheapest.name} on today's test set. If it passes, move the traffic to it and retire "
        f"{given.live.name}. The app changes nothing by itself.",
    )


def _line(name: str, price: FitPrice, amount: Money, why: str) -> FitCostLine:
    per = words.money(price.amount.amount_micros, price.amount.currency)
    return FitCostLine(
        name=name,
        how=f"{per} for {price.per}. {why}",
        amount=amount,
        source_url=price.source_url,
        read_on=price.read_on,
    )


def _volume(given: Given) -> str:
    if given.volume is None:
        return "The volume is not known."
    where = given.volume_note or "It was entered by hand"
    return f"{words.tokens(given.volume)} tokens a month. {where}."


def _notes(result: FitEstimateResult) -> list[str]:
    return [
        "Training and other one-time cost is left out, because retiring brings none of it back.",
        "If other model lines use the same GPUs, retiring this one may not free them.",
        result.gpu_note,
    ]


def _unknown(given: Given) -> FitAdvice:
    asked = given.running.questions if given.running else []
    first = asked[0] if asked else None
    return FitAdvice(
        outcome=FitKeepOutcome.UNKNOWN,
        version_id=given.live.version_id,
        version_name=given.live.name,
        headline="Nobody can say yet whether the tuned model still pays",
        detail=first.text if first else "This model line has no estimate of cost and payback.",
        next_step=first.next_step if first else "Save an estimate on the page “Cost and payback”.",
        volume=_volume(given),
        tuned=None,
        others=[],
        difference=None,
        notes=[],
    )

"""What an answer rests on, then and now. Plain comparisons, without any storage."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from fractions import Fraction

from pydantic import Field

from nx_engine.contracts.pricing import round_half_even
from nx_engine.core.types import ContractModel, Money

from ..estimate import words
from ..estimate.result import FitPrice
from ..verdict.facts import FitModelFact, FitModelRole, FitRivalFact
from .volume import Volume


class FitWatched(StrEnum):
    REPLACED_PRICE = "replaced_price"
    GPU_PRICE = "gpu_price"
    RIVAL = "rival"  # the cheapest model that passes the test
    VOLUME = "volume"
    MODEL = "model"  # the replaced model or the base model, in the catalogue


class FitWatchedValue(ContractModel):
    """One thing that an answer rests on."""

    about: FitWatched
    name: str
    before: str = Field(description="When the answer was given.")
    now: str
    percent: float | None = Field(
        description="How far it has moved. Empty when it is no number, or was not known."
    )
    counts: bool = Field(description="It moved by more than the limit, so the answer is checked.")
    text: str = Field(description="The change as a sentence. Empty when nothing is different.")


UNKNOWN = "not known"


def price(
    about: FitWatched, before: FitPrice | None, now: FitPrice | None, limit: int
) -> FitWatchedValue | None:
    """The price of the replaced model or of a GPU. None when neither day has one."""
    known = now or before
    if known is None:
        return None
    name = known.text.split(",")[0]
    found = _amounts(
        about,
        name,
        (before.amount, before.per) if before else None,
        (now.amount, now.per) if now else None,
        limit,
    )
    return found.model_copy(update={"name": f"Price of {name}"})


def rival(
    before: FitRivalFact | None, now: FitRivalFact | None, limit: int
) -> FitWatchedValue | None:
    """The cheapest model that passes. Another model at about the same price changes nothing."""
    if before is None and now is None:
        return None
    if before is not None and before.per_million is None:
        return None  # an older answer, which did not keep the number
    per = "1M tokens"
    found = _amounts(
        FitWatched.RIVAL,
        "The cheapest model that passes",
        (before.per_million, per) if before and before.per_million else None,
        (now.per_million, per) if now and now.per_million else None,
        limit,
    )
    shown = {
        "before": f"{before.label}, {found.before}" if before else "none",
        "now": f"{now.label}, {found.now}" if now else "none",
    }
    if before is None or now is None:
        text = (
            f"{now.label} passes the test, and its price is known now."
            if now
            else "No other model that passes the test has a price now."
        )
        return found.model_copy(update={**shown, "text": text})
    if before.model_id != now.model_id:
        text = (
            f"The cheapest model that passes is {now.label} for {found.now} now. It was "
            f"{before.label} for {found.before}."
        )
        return found.model_copy(update={**shown, "text": text})
    return found.model_copy(
        update={**shown, "text": found.text.replace(found.name, now.label) if found.text else ""}
    )


def _amounts(
    about: FitWatched,
    name: str,
    before: tuple[Money, str] | None,
    now: tuple[Money, str] | None,
    limit: int,
) -> FitWatchedValue:
    def shown(one: tuple[Money, str] | None) -> str:
        if one is None:
            return UNKNOWN
        amount, per = one
        return f"{words.money(amount.amount_micros, amount.currency)} for {_one(per)}"

    percent: Fraction | None = None
    if before is None or now is None:
        counts, text = before is not now, ""
        if counts:
            text = (
                f"The price of {name} no longer counts."
                if before
                else f"The price of {name} was not known, and it is in the price book now."
            )
    elif before[0].currency != now[0].currency:
        counts, text = True, f"The price of {name} is in {now[0].currency} now."
    else:
        percent = _moved(before[0].amount_micros, now[0].amount_micros)
        counts = _is_over(before[0].amount_micros, now[0].amount_micros, limit)
        text = ""
        if before[0].amount_micros != now[0].amount_micros:
            text = f"The price of {name} {_went(percent)}, from {shown(before)} to {shown(now)}."
    return FitWatchedValue(
        about=about,
        name=name,
        before=shown(before),
        now=shown(now),
        percent=None if percent is None else float(percent),
        counts=counts,
        text=text,
    )


def volume(before: int | None, now: Volume | None, limit: int) -> FitWatchedValue | None:
    """The volume of the estimate against the one that is measured today."""
    if before is None and now is None:
        return None
    was = UNKNOWN if before is None else f"{words.tokens(before)} tokens a month"
    if now is None:  # entered by hand, and nothing measures it
        return FitWatchedValue(
            about=FitWatched.VOLUME,
            name="Volume",
            before=was,
            now="not measured",
            percent=None,
            counts=False,
            text="",
        )
    is_now = f"{words.tokens(now.per_month)} tokens a month"
    if before is None:
        percent, counts, text = None, True, f"The volume is known now: {is_now}."
    else:
        percent = _moved(before, now.per_month)
        counts = _is_over(before, now.per_month, limit)
        text = (
            ""
            if before == now.per_month
            else f"The volume {_went(percent)}, from {was} to {is_now}."
        )
    return FitWatchedValue(
        about=FitWatched.VOLUME,
        name="Volume",
        before=was,
        now=is_now,
        percent=None if percent is None else float(percent),
        counts=counts,
        text=text,
    )


_ROLES = {
    FitModelRole.REPLACED: "The model that does the work today",
    FitModelRole.BASE: "The base model",
}


def models(
    before: Sequence[FitModelFact] | None,
    now: Sequence[FitModelFact],
    decided_on: date,
    today: date,
) -> list[FitWatchedValue]:
    """A model has no percent. Each of these changes counts: it left the catalogue, its files are
    other ones, or its provider ends it."""
    if before is None:  # an older answer, which did not keep them
        return []
    found = []
    for old in before:
        same = (one for one in now if (one.role, one.model_id) == (old.role, old.model_id))
        new = next(same, None)
        text = _model_text(old, new, decided_on, today)
        found.append(
            FitWatchedValue(
                about=FitWatched.MODEL,
                name=_ROLES[old.role],
                before=_model(old, decided_on),
                now="not in the catalogue" if new is None else _model(new, today),
                percent=None,
                counts=bool(text),
                text=text,
            )
        )
    return found


def _model(model: FitModelFact, on: date) -> str:
    text = model.name
    if model.revision:
        text += f", files {model.revision[:7]}"
    if model.retires_on is not None:
        ended = model.retires_on <= on
        text += f", {'ended' if ended else 'ends'} on {model.retires_on}"
    return text


def _model_text(old: FitModelFact, new: FitModelFact | None, decided_on: date, today: date) -> str:
    if new is None:
        return f"{old.name} is no longer in the catalogue."
    if old.revision != new.revision and new.revision is not None:
        return f"{new.name} has other files in the catalogue now ({new.revision[:7]})."
    ends = new.retires_on
    if ends is None:
        return f"{new.name} has no end date any more." if old.retires_on else ""
    if ends <= today and (old.retires_on != ends or decided_on < ends):
        return f"The provider of {new.name} ended it on {ends}."
    if old.retires_on != ends:
        return f"The provider of {new.name} ends it on {ends}."
    return ""


# --- how far


def _moved(before: int, now: int) -> Fraction | None:
    """In percent of the older number. None when that was zero."""
    return Fraction(now - before, before) * 100 if before else None


def _is_over(before: int, now: int, limit: int) -> bool:
    return abs(now - before) * 100 > limit * before


def _went(percent: Fraction | None) -> str:
    if percent is None:
        return "changed"
    size = abs(percent)
    by = "less than 1" if size < 1 else str(round_half_even(size))
    return f"{'fell' if percent < 0 else 'rose'} by {by}%"


def _one(per: str) -> str:
    return per if per[:1].isdigit() else f"one {per}"

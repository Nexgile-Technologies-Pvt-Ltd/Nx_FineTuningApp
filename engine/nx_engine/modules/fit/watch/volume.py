"""How many tokens a task uses now.

It is an average of up to 91 days, so that a holiday or a busy week does not decide.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction

from sqlalchemy.orm import Session

from nx_engine.contracts.router import DecisionFilter, Router, UsageGroup

from ..estimate import words
from ..estimate.inputs import FitEstimateInputs
from ..estimate.proposal import MOST_DAYS, PriceOf, a_month, recent_use

#: Four whole weeks. Fewer days say too little about a month.
LAST_DAYS = 28


@dataclass(frozen=True, slots=True, kw_only=True)
class Volume:
    """A measured volume."""

    per_month: int
    days: int
    note: str
    """Where it comes from."""
    lately: int | None = None
    """The same for the last 28 days alone. None when the whole time is hardly longer."""

    def told(self, limit_percent: int) -> str:
        """The average that counts, and how far the last weeks are from it."""
        text = (
            f"{self.note}. The app uses the average of these {self.days} days, which is "
            f"{words.tokens(self.per_month)} tokens a month."
        )
        if self.lately is None or not self.per_month:
            return text
        apart = Fraction(self.lately - self.per_month, self.per_month) * 100
        if abs(apart) <= limit_percent:
            return text
        less = "less" if apart < 0 else "more"
        return (
            f"{text} The last {LAST_DAYS} days alone had {words.plain(abs(round(apart)))}% {less}. "
            "That can be a holiday or a busy time, so the longer average decides."
        )


def from_imports(
    session: Session,
    project_id: str,
    inputs: FitEstimateInputs,
    price_of: PriceOf,
    *,
    after: datetime | None = None,
    until: datetime | None = None,
) -> Volume | None:
    """From the imported token use of the model that the estimate replaces, or of the largest one.
    With ``after`` and ``until``, only from the days in between."""
    if not inputs.task:
        return None
    found = recent_use(
        session,
        project_id,
        inputs.task,
        after=after.date() if after else None,
        until=until.date() if until else None,
    )
    if found is None or found.span < LAST_DAYS:
        return None
    named = [
        use
        for name, use in found.uses.items()
        if inputs.replaces is not None
        and (price := price_of(name, found.last)) is not None
        and price.model == inputs.replaces.model
    ]
    main = max(named or found.uses.values(), key=lambda use: (use.tokens, use.model))
    since = found.last - timedelta(days=LAST_DAYS - 1)
    lately = sum(tokens for day, tokens in main.days.items() if day >= since)
    return Volume(
        per_month=a_month(main.tokens, found.span),
        days=found.span,
        note=found.note,
        lately=a_month(lately, LAST_DAYS) if found.span >= 2 * LAST_DAYS else None,
    )


def from_gateway(
    router: Router,
    project_id: str,
    line_id: str,
    now: datetime,
    *,
    after: datetime | None = None,
    task: str | None = None,
) -> Volume | None:
    """From the log of the gateway: all requests of the tasks that this model line answers, whichever
    model answered them. None before the log is four weeks old.

    ``after`` leaves out what came before it. ``task`` counts when the line has answered nothing.
    """
    most = MOST_DAYS if after is None else min(MOST_DAYS, (now - after).days)

    def tokens(since: datetime, until: datetime | None = None) -> tuple[int, int]:
        """Tokens and requests."""
        rows = [
            row
            for name in tasks
            for row in router.usage(
                DecisionFilter(project_id=project_id, task=name, since=since, until=until)
            )
        ]
        return sum(row.input_tokens + row.output_tokens for row in rows), sum(
            row.requests for row in rows
        )

    started = now - timedelta(days=most)
    rows = router.usage(
        DecisionFilter(line_id=line_id, since=started, until=now), by=(UsageGroup.TASK,)
    )
    tasks = sorted({name for row in rows if (name := row.keys[UsageGroup.TASK])})
    if not tasks and task:
        tasks = [task]
    if not tasks:
        return None
    week = timedelta(days=7)
    for days in sorted({most, 2 * LAST_DAYS, LAST_DAYS}, reverse=True):
        since = now - timedelta(days=days)
        # the log is at least this old
        if LAST_DAYS <= days <= most and tokens(since, since + week)[1]:
            break
    else:
        return None
    lately = tokens(now - timedelta(days=LAST_DAYS), now)[0]
    return Volume(
        per_month=a_month(tokens(since, now)[0], days),
        days=days,
        note=f"From the log of the gateway, the {days} days up to {_day(now)}",
        lately=a_month(lately, LAST_DAYS) if days > LAST_DAYS else None,
    )


def with_volume(inputs: FitEstimateInputs, volume: Volume) -> FitEstimateInputs:
    """The same estimate for another volume. A low and a high volume that somebody entered move with
    it."""

    def moved(other: int | None) -> int | None:
        if other is None or not inputs.volume:
            return None
        return other * volume.per_month // inputs.volume

    return inputs.model_copy(
        update={
            "volume": volume.per_month,
            "volume_low": moved(inputs.volume_low),
            "volume_high": moved(inputs.volume_high),
            "volume_note": volume.note,
        }
    )


def _day(at: datetime) -> date:
    return at.date()


type RouterOf = Callable[[], Router | None]

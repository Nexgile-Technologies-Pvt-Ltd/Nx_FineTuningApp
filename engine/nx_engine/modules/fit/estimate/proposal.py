"""The first values of a new estimate, from what the app already knows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import Datasets, RowKind, VersionState
from nx_engine.contracts.pricing import Pricing, TokenPrice
from nx_engine.contracts.projects import ModelLine

from ..models import UsageRow
from ..usage.ranking import UsageFilter
from . import words
from .inputs import FitEstimateInputs, FitReplacedModel, FitServingInput

type PriceOf = Callable[[str, date], TokenPrice | None]

DAYS_IN_A_MONTH = Fraction(365, 12)
#: 13 whole weeks. A month alone would follow each holiday, and a year would hide what changed.
MOST_DAYS = 91
USUAL_PEAK = 3  # proposed
#: The basis of the numbers in section 2 of docs/requirements.md: two H100 at list price.
PLANNING_GPU = ("nvidia-h100-sxm5", "own_gpu:modal")


@dataclass(frozen=True, slots=True, kw_only=True)
class Proposal:
    inputs: FitEstimateInputs
    notes: tuple[str, ...]
    """Where the values come from."""
    tasks: tuple[str, ...]
    """The tasks in the imported token use, for the user to choose from."""


@dataclass(slots=True)
class _Use:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    requests: int = 0
    incomplete: int = 0  # lines without input or output tokens
    days: dict[date, int] = field(default_factory=dict)

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def propose(
    session: Session,
    line: ModelLine,
    task: str | None,
    price_of: PriceOf,
    pricing: Pricing,
    datasets: Datasets,
    now: datetime,
) -> Proposal:
    notes: list[str] = []
    known = _tasks(session, line.project_id)
    if task is None:
        same = [name for name in known if name.casefold() == line.name.strip().casefold()]
        task = same[0] if same else known[0] if len(known) == 1 else None
    values: dict[str, object] = {}
    if not known:
        notes.append("No token use has been imported for this project.")
    elif task is None:
        notes.append("Choose the task in the imported token use that this model line is for.")
    else:
        values = _from_use(session, line.project_id, task, price_of, notes)
    if pricing.gpu_price(*PLANNING_GPU, now).price is not None:
        gpu, path = PLANNING_GPU
        values["serving"] = FitServingInput(
            gpu=gpu, path=path, peak_factor=Decimal(str(values.pop("peak", USUAL_PEAK)))
        )
        notes.append(
            "Two rented H100 are the starting point. Change them to the GPUs you would use."
        )
    values.pop("peak", None)
    version = next(
        (
            version
            for version in datasets.list_versions(line_id=line.id)
            if version.state is VersionState.FROZEN and RowKind.CHAT in version.kinds
        ),
        None,
    )
    if version is not None:
        values["dataset_version_id"] = version.id
        notes.append(
            f"The dataset is {version.dataset_name}, version {version.number}, "
            f"with {version.row_count:,} rows."
        )
    inputs = FitEstimateInputs.model_validate(values)
    return Proposal(inputs=inputs, notes=tuple(notes), tasks=known)


def _tasks(session: Session, project_id: str) -> tuple[str, ...]:
    chosen = UsageFilter(project_id=project_id)
    query = select(UsageRow.task).where(*chosen.conditions(), UsageRow.task != "").distinct()
    return tuple(session.scalars(query.order_by(UsageRow.task).limit(200)))


def _from_use(
    session: Session, project_id: str, task: str, price_of: PriceOf, notes: list[str]
) -> dict[str, object]:
    found = recent_use(session, project_id, task)
    if found is None:
        notes.append(f"No token use counts for the task “{task}”.")
        return {}
    uses, last = found.uses, found.last
    main = max(uses.values(), key=lambda use: (use.tokens, use.model))
    span = found.span
    values: dict[str, object] = {"task": task}
    others = [use for use in uses.values() if use is not main and use.tokens]
    if main.tokens:
        monthly = a_month(main.tokens, span)
        share = Fraction(main.input_tokens, main.tokens)
        values |= {
            "volume": monthly,
            "input_share": _decimal(share),
            "volume_note": found.note,
        }
        notes.append(
            f"“{task}” used {words.tokens(main.tokens)} tokens in {span} days, which is "
            f"{words.tokens(monthly)} a month."
        )
        if main.input_tokens:
            values["cached_share_of_input"] = _decimal(
                Fraction(min(main.cached_tokens, main.input_tokens), main.input_tokens)
            )
        if main.requests:
            values["typical_input_tokens"] = main.input_tokens // main.requests
        busiest = Fraction(max(main.days.values()) * span, main.tokens)
        if busiest > USUAL_PEAK:
            values["peak"] = _decimal(busiest, places=1)
            notes.append(f"The busiest day had {words.plain(busiest)} times the average.")
    if found.has_older:
        notes.append(f"Only the last {MOST_DAYS} days count. What was used before is left out.")
    if span < 28:
        notes.append(f"{span} days are little to go by. Import a longer time if you can.")
    if main.incomplete:
        notes.append(
            f"{main.incomplete:,} lines do not give all tokens, so the real volume is higher."
        )
    if others:
        named = ", ".join(sorted(use.model or "a model without a name" for use in others)[:3])
        more = words.tokens(sum(use.tokens for use in others))
        notes.append(f"{more} tokens of other models are not counted: {named}.")
    price = price_of(main.model, last)
    if price is not None:
        values["replaces"] = FitReplacedModel(model=price.model, path=str(price.path))
    elif main.model:
        notes.append(f"The price book has no price for {main.model}.")
    return values


@dataclass(frozen=True, slots=True, kw_only=True)
class RecentUse:
    """What the imported token use says about a task in its last days, by the name of the model."""

    uses: dict[str, _Use]
    first: date
    last: date
    has_older: bool

    @property
    def span(self) -> int:
        return (self.last - self.first).days + 1

    @property
    def note(self) -> str:
        return f"From the token use of {self.span} days, {self.first} to {self.last}"


def a_month(tokens: int, days: int) -> int:
    return round(tokens * DAYS_IN_A_MONTH / days)


def recent_use(
    session: Session,
    project_id: str,
    task: str,
    *,
    after: date | None = None,
    until: date | None = None,
) -> RecentUse | None:
    """Of the last days with data, because the newest import can be older than today. ``after`` and
    ``until`` leave out what was used on that first day and before it, or after that last day."""
    begin = after + timedelta(days=1) if after else None
    every = UsageFilter(project_id=project_id, task=task, first_day=begin, last_day=until)
    query = select(func.min(UsageRow.day), func.max(UsageRow.day)).where(*every.conditions())
    oldest, last = session.execute(query).one()
    if last is None:
        return None
    since = last - timedelta(days=MOST_DAYS - 1)
    if begin is not None:
        since = max(since, begin)
    chosen = replace(every, first_day=since)
    uses = _uses(session, chosen)
    first = min(day for use in uses.values() for day in use.days)
    return RecentUse(uses=uses, first=first, last=last, has_older=oldest < since)


def _uses(session: Session, chosen: UsageFilter) -> dict[str, _Use]:
    query = (
        select(
            UsageRow.model,
            UsageRow.day,
            func.coalesce(func.sum(UsageRow.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(UsageRow.output_tokens), 0).label("output_tokens"),
            func.sum(UsageRow.cached_tokens).label("cached_tokens"),
            func.sum(UsageRow.requests).label("requests"),
        )
        .where(*chosen.conditions())
        .group_by(UsageRow.model, UsageRow.day)
    )
    uses: dict[str, _Use] = {}
    for found in session.execute(query):
        use = uses.setdefault(found.model, _Use(found.model))
        tokens = int(found.input_tokens) + int(found.output_tokens)
        use.input_tokens += int(found.input_tokens)
        use.output_tokens += int(found.output_tokens)
        use.cached_tokens += int(found.cached_tokens)
        use.requests += int(found.requests)
        use.days[found.day] = use.days.get(found.day, 0) + tokens
    incomplete = (
        select(UsageRow.model, func.sum(UsageRow.lines))
        .where(
            *chosen.conditions(),
            UsageRow.input_tokens.is_(None) | UsageRow.output_tokens.is_(None),
        )
        .group_by(UsageRow.model)
    )
    for model, lines in session.execute(incomplete):
        uses[model].incomplete = int(lines)
    return uses


def _decimal(share: Fraction, places: int = 4) -> Decimal:
    return Decimal(round(share * 10**places)).scaleb(-places)

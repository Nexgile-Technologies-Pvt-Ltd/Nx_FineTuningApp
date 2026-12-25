"""Collects what a net saving rests on: the ledger, the log of the router and the baselines."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import cache

from sqlalchemy import ColumnElement, case, exists, func, select
from sqlalchemy.orm import Session, aliased

from nx_engine.contracts.cost import Activity
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.contracts.router import (
    MAX_LIMIT,
    DecisionEntry,
    DecisionFilter,
    Result,
    Router,
    UsageGroup,
    UsageRow,
    Verdict,
)
from nx_engine.core import db

from ..finance.charges import add_up
from ..finance.month import Month
from ..models import EntryRow, LiveTimeRow
from .facts import DayFacts, GpuUse, LineFacts, Made, Use
from .statement import MADE

ANSWERS = frozenset({Result.ANSWERED, Result.ANSWERED_BY_FALLBACK, Result.CANCELLED})
"""A caller who hangs up would have done so with the old model too, and paid it as well."""
FAILURES = frozenset({Result.FAILED, Result.INTERRUPTED})
INSTEAD = frozenset({Result.ANSWERED_BY_FALLBACK})

MOST_LISTED = 10_000
"""Answers of other models that are looked at one by one in a month."""


@dataclass(frozen=True, slots=True)
class Sources:
    """The other modules. Each gives None while it is off or played by a stand-in, because a
    saving is never worked out from made-up traffic."""

    fit: Callable[[], Fit | None]
    router: Callable[[], Router | None]
    versions: Callable[[], Registry | None]


@dataclass(slots=True)
class Traffic:
    days: dict[tuple[str, date], DayFacts] = field(default_factory=dict)
    not_listed: dict[str | None, int] = field(default_factory=dict)
    """By project: answers of other models that the log does not explain any more."""


def read_facts(
    sources: Sources,
    month: Month,
    now: datetime,
    spread_months: int,
    projects: Mapping[str, str | None],
    only: str | None = None,
) -> dict[str, LineFacts]:
    """What is known about each line in this month. ``projects`` names the project of each line.
    A line without costs and without requests is not in it, unless it is the only one asked for."""
    router, fit = sources.router(), sources.fit()
    traffic = _read_traffic(router, sources.versions(), month, now, only) if router else Traffic()
    made: dict[str, list[Made]] = defaultdict(list)
    own_gpus: set[str] = set()
    with db.read_session() as session:
        for day in _days(month, now):
            own_gpus |= _read_day(session, day, traffic.days, only)
        for line_id, one in _read_made(session, month, spread_months, only):
            made[line_id].append(one)
    lines = {line_id for line_id, _ in traffic.days} | set(made) | ({only} if only else set())
    return {
        line_id: LineFacts(
            line_id=line_id,
            month=month,
            now=now,
            baselines=fit.baselines(line_id) if fit else (),
            days={day: it for (of, day), it in traffic.days.items() if of == line_id},
            made=made[line_id],
            spread_months=spread_months,
            traffic_known=router is not None,
            own_gpus=line_id in own_gpus,
            instead_not_listed=traffic.not_listed.get(projects.get(line_id), 0),
        )
        for line_id in sorted(lines)
    }


def _days(month: Month, now: datetime) -> Iterator[date]:
    day = month.start.date()
    while day <= min(month.last_day, now.astimezone(UTC).date()):
        yield day
        day += timedelta(days=1)


def _span(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


def _of(days: dict[tuple[str, date], DayFacts], line_id: str, day: date) -> DayFacts:
    return days.setdefault((line_id, day), DayFacts(day))


# --- The log of the router --------------------------------------------------------------------------


def _read_traffic(
    router: Router, versions: Registry | None, month: Month, now: datetime, only: str | None
) -> Traffic:
    found = Traffic()
    whole = DecisionFilter(since=month.start, until=month.end, line_id=only)
    if any(row.keys[UsageGroup.LINE] for row in router.usage(whole, by=(UsageGroup.LINE,))):
        for day in _days(month, now):
            start, end = _span(day)
            for results in (ANSWERS, FAILURES):
                where = DecisionFilter(since=start, until=end, line_id=only, results=results)
                for row in router.usage(where, by=(UsageGroup.LINE,)):
                    if line_id := row.keys[UsageGroup.LINE]:
                        facts = _of(found.days, line_id, day)
                        _add_row(facts.answered if results is ANSWERS else facts.failed, row)
    _read_other_models(router, versions, month, only, found)
    return found


def _add_row(use: Use, row: UsageRow) -> None:
    use.requests += row.requests
    use.without_tokens += row.requests_without_tokens
    use.input_tokens += row.input_tokens
    use.cached_tokens += min(row.cached_input_tokens, row.input_tokens)
    use.output_tokens += row.output_tokens
    if row.cost is None:
        use.without_price += row.requests - row.requests_without_tokens
    else:
        use.paid[row.cost.currency] += row.cost.total_picos


def _read_other_models(
    router: Router, versions: Registry | None, month: Month, only: str | None, found: Traffic
) -> None:
    """The requests that a model line could not answer, so that another model did. Only the single
    entries of the log say which line that was."""
    where = DecisionFilter(since=month.start, until=month.end, results=INSTEAD)
    expected = {
        row.keys[UsageGroup.PROJECT]: row.requests
        for row in _one_for_each_project(router.usage(where, by=(UsageGroup.PROJECT,)))
    }
    if not expected:
        return
    line_of = _lines_of_versions(versions)
    listed = 0
    cursor: str | None = None
    while listed < MOST_LISTED:
        page = router.list_decisions(where, cursor=cursor, limit=MAX_LIMIT)
        for entry in page.items:
            listed += 1
            expected[entry.project_id] = expected.get(entry.project_id, 0) - 1
            line_id = failed_line(entry, line_of)
            if line_id and line_id != entry.line_id and only in (None, line_id):
                day = entry.at.astimezone(UTC).date()
                _add_entry(_of(found.days, line_id, day).instead, entry)
        cursor = page.next_cursor
        if cursor is None:
            break
    found.not_listed = {project: count for project, count in expected.items() if count > 0}


def _one_for_each_project(rows: Sequence[UsageRow]) -> Iterator[UsageRow]:
    """There is a row for each currency. Only the number of requests counts here."""
    together: dict[str | None, UsageRow] = {}
    for row in rows:
        project = row.keys[UsageGroup.PROJECT]
        before = together.get(project)
        together[project] = (
            row if before is None else replace(row, requests=row.requests + before.requests)
        )
    yield from together.values()


def failed_line(entry: DecisionEntry, line_of: Callable[[str], str | None]) -> str | None:
    """The model line that should have answered: the first one that was asked and failed."""
    for candidate in entry.decision.candidates:
        if candidate.verdict is Verdict.FAILED and candidate.version_id:
            return line_of(candidate.version_id)
    return None


def _add_entry(use: Use, entry: DecisionEntry) -> None:
    use.requests += 1
    if entry.input_tokens is None or entry.output_tokens is None:
        use.without_tokens += 1
        return
    use.input_tokens += entry.input_tokens
    use.cached_tokens += min(entry.cached_input_tokens or 0, entry.input_tokens)
    use.output_tokens += entry.output_tokens
    if entry.cost is None:
        use.without_price += 1
    else:
        use.paid[entry.cost.currency] += entry.cost.total_picos


def _lines_of_versions(versions: Registry | None) -> Callable[[str], str | None]:
    @cache
    def line_of(version_id: str) -> str | None:
        if versions is not None:
            try:
                return versions.get(version_id).line_id
            except RegistryError:
                pass  # it is deleted. This module may still know when it was live
        with db.read_session() as session:
            return session.scalar(
                select(LiveTimeRow.line_id).where(LiveTimeRow.version_id == version_id).limit(1)
            )

    return line_of


# --- The ledger -------------------------------------------------------------------------------------


def _read_day(
    session: Session, day: date, days: dict[tuple[str, date], DayFacts], only: str | None
) -> set[str]:
    """Add what the ledger has for answers on this day. Gives the lines that ran on own GPUs."""
    start, end = _span(day)
    where: list[ColumnElement[bool]] = [
        EntryRow.activity == Activity.SERVING.value,
        EntryRow.occurred_at >= start,
        EntryRow.occurred_at < end,
        EntryRow.line_id == only if only else EntryRow.line_id.is_not(None),
    ]
    is_gpu = EntryRow.gpu_time.is_not(None)
    for added in add_up(session, where, None, (EntryRow.line_id, is_gpu, EntryRow.idle)):
        line_id, of_gpus, idle = added.owner
        facts = _of(days, line_id, day)
        if of_gpus:
            gpus = _gpus(facts, idle)
            gpus.open_entries += added.open_entries
        else:
            facts.open_requests += added.open_entries
        if added.currency is not None:
            paid = gpus.paid if of_gpus else facts.token_costs
            paid[added.currency] += added.picos
    correction = aliased(EntryRow)
    corrected = exists().where(correction.corrects == EntryRow.id)
    is_free = (EntryRow.amount_micros == 0) & EntryRow.price_id.is_(None) & ~corrected
    seconds = EntryRow.gpu_count * EntryRow.gpu_time
    of_gpus = (
        select(
            EntryRow.line_id,
            EntryRow.idle,
            func.sum(seconds),
            func.sum(case((is_free, seconds), else_=0)),
        )
        .where(*where, is_gpu, EntryRow.corrects.is_(None))
        .group_by(EntryRow.line_id, EntryRow.idle)
    )
    for line_id, idle, whole, free in session.execute(of_gpus):
        gpus = _gpus(_of(days, str(line_id), day), idle)
        gpus.seconds += int(whole or 0)
        gpus.free_seconds += int(free or 0)
    on_own = case((EntryRow.path.like("own_gpu:%"), 1), else_=0)
    not_said = case((EntryRow.cached_input_tokens.is_(None), 1), else_=0)
    of_requests = (
        select(EntryRow.line_id, func.sum(not_said), func.sum(on_own))
        .where(*where, EntryRow.input_tokens > 0, EntryRow.corrects.is_(None))
        .group_by(EntryRow.line_id)
    )
    own_gpus = set()
    for line_id, unknown, here in session.execute(of_requests):
        _of(days, str(line_id), day).cached_unknown += int(unknown or 0)
        if here:
            own_gpus.add(str(line_id))
    return own_gpus


def _gpus(facts: DayFacts, idle: bool | None) -> GpuUse:
    if idle is None:
        return facts.unmeasured
    return facts.waited if idle else facts.worked


def _read_made(
    session: Session, month: Month, spread_months: int, only: str | None
) -> Iterator[tuple[str, Made]]:
    """What making the models cost, in each month that this one carries a part of."""
    paid_in = month
    for _ in range(spread_months):
        where: Collection[ColumnElement[bool]] = [
            EntryRow.activity.in_([activity.value for activity in MADE]),
            EntryRow.occurred_at >= paid_in.start,
            EntryRow.occurred_at < paid_in.end,
            EntryRow.line_id == only if only else EntryRow.line_id.is_not(None),
        ]
        found: dict[tuple[str, str], tuple[dict[str, int], int]] = {}
        for added in add_up(session, list(where), None, (EntryRow.line_id, EntryRow.activity)):
            line_id, activity = added.owner
            paid, open_entries = found.get((line_id, activity), ({}, 0))
            if added.currency is not None:
                paid[added.currency] = paid.get(added.currency, 0) + added.picos
            found[line_id, activity] = (paid, open_entries + added.open_entries)
        for (line_id, activity), (paid, open_entries) in sorted(found.items()):
            yield line_id, Made(Activity(activity), paid_in, paid, open_entries)
        paid_in = paid_in.before()

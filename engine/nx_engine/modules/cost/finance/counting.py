"""The written rule that says what counts towards the price, and why. No model is asked (FIN-5).

How the app is priced is not decided yet: docs/requirements.md, "Decisions needed before the
build". So the rule is a setting. As long as nobody changes it, it follows the recommendation there:
one price for each production model line, with retraining included.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from ..names import CostOwner
from .charges import PaidRun
from .month import Month, day_in_words
from .reports import CostCountingRule, CostLineCount, CostRunCount, LineCountsWhen, RunKind


@dataclass(frozen=True, slots=True)
class LiveTime:
    """From when to when one version was live."""

    line: CostOwner
    project: CostOwner
    version: str
    run_id: str
    started_at: datetime
    ended_at: datetime | None

    def days(self, month: Month, until: datetime) -> frozenset[date]:
        """The days of the month, in UTC, on which it was live for any time at all."""
        began = self.started_at.astimezone(UTC)
        start = max(began, month.start)
        end = min((self.ended_at or until).astimezone(UTC), until, month.end)
        if end < start or start >= month.end or (end == start and began < start):
            return frozenset()
        last = max(start, end - timedelta(microseconds=1)).date()
        count = (last - start.date()).days + 1
        return frozenset(start.date() + timedelta(days=n) for n in range(count))


@dataclass(frozen=True, slots=True)
class KnownLine:
    """A line that is there now."""

    line: CostOwner
    project: CostOwner
    created_at: datetime


def _days(count: int) -> str:
    return "1 day" if count == 1 else f"{count} days"


def in_words(rule: CostCountingRule) -> str:
    if rule.line_counts_when is LineCountsWhen.LIVE_ON_LAST_DAY:
        line = "A model line counts when one of its versions was live on the last day of the month."
    else:
        line = (
            "A model line counts when one of its versions was live on at least "
            f"{_days(rule.at_least_days)} of the month."
        )
    extra = {
        (False, False): "Retrains and experiments are included and do not count.",
        (True, False): "Each retrain counts too. Experiments are included and do not count.",
        (False, True): "Each experiment counts too. Retrains are included and do not count.",
        (True, True): "Each retrain and each experiment counts too.",
    }[rule.count_retrains, rule.count_experiments]
    return (
        f"{line} A day counts as soon as a version was live for a part of it, in UTC. "
        f"A version that is only tested, or takes a part of the traffic, is not live. {extra}"
    )


def count_lines(
    rule: CostCountingRule,
    month: Month,
    now: datetime,
    lines: Sequence[KnownLine],
    live: Sequence[LiveTime],
) -> list[CostLineCount]:
    """One answer for each line that was there before the month ended. A line that was deleted since
    has one too, when it was live."""
    there = {it.line.id: (it.line, it.project) for it in lines}
    owners = {it.line.id: there[it.line.id] for it in lines if it.created_at < month.end}
    until = min(now, month.end)
    times: dict[str, list[LiveTime]] = {}
    for time in live:
        if time.days(month, until):
            times.setdefault(time.line.id, []).append(time)
            owners.setdefault(time.line.id, there.get(time.line.id, (time.line, time.project)))
    counted = [
        _count_line(rule, month, until, line, project, times.get(line.id, []), line.id in there)
        for line, project in owners.values()
    ]
    return sorted(
        counted, key=lambda it: (not it.counts, it.project.label, it.line.label, it.line.id)
    )


def _count_line(
    rule: CostCountingRule,
    month: Month,
    until: datetime,
    line: CostOwner,
    project: CostOwner,
    times: Sequence[LiveTime],
    is_there: bool,
) -> CostLineCount:
    days = frozenset[date]().union(*(time.days(month, until) for time in times))
    versions = list(dict.fromkeys(time.version for time in times))
    so_far = until < month.end
    counts, reason = _decide(rule, month, until, days, versions, so_far)
    return CostLineCount(
        line=line,
        project=project,
        deleted=not is_there,
        days_live=len(days),
        versions=versions,
        counts=counts,
        reason=reason if is_there else f"{reason} The line was deleted since.",
    )


def _decide(
    rule: CostCountingRule,
    month: Month,
    until: datetime,
    days: Collection[date],
    versions: Sequence[str],
    so_far: bool,
) -> tuple[bool, str]:
    if not days:
        when = (
            f"has not been live in {month.words} so far"
            if so_far
            else f"was not live in {month.words}"
        )
        return False, f"It {when}."
    was_live = (
        f"It was live on {_days(len(days))} of {month.words}{' so far' if so_far else ''}, "
        f"with {_list(versions)}."
    )
    if rule.line_counts_when is LineCountsWhen.LIVE_FOR_DAYS:
        needed = f"The rule asks for at least {_days(rule.at_least_days)}."
        return len(days) >= rule.at_least_days, f"{was_live} {needed}"
    last = until.astimezone(UTC).date() if so_far else month.last_day
    name = "today" if so_far else f"on the last day, {day_in_words(last)}"
    if last in days:
        return True, f"{was_live} The rule asks for the last day, and it was live {name}."
    return False, f"{was_live} The rule asks for the last day, and it was not live {name}."


def count_runs(
    rule: CostCountingRule,
    month: Month,
    now: datetime,
    runs: Iterable[PaidRun],
    live: Sequence[LiveTime],
    line_names: Mapping[str | None, CostOwner | None],
    project_names: Mapping[str | None, CostOwner | None],
) -> list[CostRunCount]:
    """What was trained in the month, whether its model went live, and whether that counts."""
    known = [time for time in live if time.started_at < month.end]
    first_time = {time.run_id: time for time in sorted(known, key=_start, reverse=True)}
    found = []
    for run in runs:
        time = first_time.get(run.job_id)
        before = [
            it for it in known if time and it.line.id == time.line.id and _start(it) < _start(time)
        ]
        kind, counts, reason = _kind(rule, month, now < month.end, time, before)
        found.append(
            CostRunCount(
                job_id=run.job_id,
                line=line_names.get(run.line_id),
                project=project_names.get(run.project_id),
                first_cost_at=run.first_cost_at,
                kind=kind,
                version=time.version if time else None,
                counts=counts,
                reason=reason,
            )
        )
    return found


def _start(time: LiveTime) -> datetime:
    return time.started_at


def _kind(
    rule: CostCountingRule,
    month: Month,
    so_far: bool,
    time: LiveTime | None,
    before: Sequence[LiveTime],
) -> tuple[RunKind, bool, str]:
    if time is None:
        counts = rule.count_experiments
        rest = "The rule counts each experiment." if counts else "Experiments are included."
        when = (
            "has not gone live so far" if so_far else f"did not go live by the end of {month.words}"
        )
        return RunKind.EXPERIMENT, counts, f"An experiment: its model {when}. {rest}"
    if not before:
        return (
            RunKind.FIRST_MODEL,
            False,
            f"It made {time.version}, the first version of its line to go live. "
            "It belongs to the line and does not count again.",
        )
    counts = rule.count_retrains
    rest = "The rule counts each retrain." if counts else "Retrains are included."
    earlier = max(before, key=_start).version
    return RunKind.RETRAIN, counts, f"A retrain: {time.version} went live after {earlier}. {rest}"


def _list(versions: Sequence[str]) -> str:
    if len(versions) < 2:
        return "".join(versions)
    return f"{', '.join(versions[:-1])} and {versions[-1]}"

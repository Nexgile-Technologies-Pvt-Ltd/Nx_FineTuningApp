"""The four panels, day by day. Nothing is estimated: a day without a number stays a gap."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from nx_engine.contracts import pricing
from nx_engine.contracts.monitoring import Monitoring, PointState, TrafficKind, TrafficPoint
from nx_engine.contracts.router import DecisionFilter, UsageGroup
from nx_engine.contracts.security import Audit, AuditFilter
from nx_engine.core.types import Money

from ..value import LeftOut, Sums, Traffic, Value
from ..value_words import notes_of
from .changes import NewStart
from .span import DAY, Asked, midnight
from .views import (
    DataBegins,
    Drift,
    DriftDay,
    Nothing,
    PanelName,
    Quality,
    QualityDay,
    Savings,
    SavingsDay,
    TrafficDay,
    TrafficShare,
    VersionRequests,
)

MOST_POINTS = 5_000
"""More than ten years of days with one version (proposed)."""
REMOVED = "security.data_removed_by_rule"
"""The entry that says that a rule removed old numbers, with `what` (a panel) and `before`."""
_NO_VALUE = (PointState.NOT_ENOUGH_DATA, PointState.NOT_RUN, PointState.STARTING)


# --- Who answered ----------------------------------------------------------------------------------


@dataclass(slots=True)
class Requests:
    """The requests of the project that a model got, by day. Tests are left out."""

    of_project: dict[datetime, int] = field(default_factory=dict)
    of_line: dict[datetime, dict[str | None, int]] = field(default_factory=dict)

    @property
    def is_known(self) -> bool:
        return any(self.of_line.values())

    def of_version(self, version_id: str, day: datetime) -> int:
        return self.of_line.get(day, {}).get(version_id, 0)


def requests(asked: Asked, router: Traffic) -> Requests:
    found = Requests()
    for day in asked.days():
        where = DecisionFilter(since=day, until=day + DAY, project_id=asked.project_id)
        total, mine = 0, defaultdict[str | None, int](int)
        by = (UsageGroup.LINE, UsageGroup.VERSION, UsageGroup.KIND)
        for row in router.usage(where, by=by):
            if row.keys[UsageGroup.KIND] is None:  # no model got it
                continue
            total += row.requests
            if row.keys[UsageGroup.LINE] == asked.line_id:
                mine[row.keys[UsageGroup.VERSION]] += row.requests
        found.of_project[day], found.of_line[day] = total, dict(mine)
    return found


def traffic(asked: Asked, found: Requests) -> TrafficShare:
    days = [
        TrafficDay(
            start=day,
            end=day + DAY,
            requests=found.of_project[day],
            versions=[
                VersionRequests(version_id=version, requests=count)
                for version, count in sorted(found.of_line[day].items(), key=lambda it: str(it[0]))
            ],
        )
        for day in found.of_project
    ]
    if not any(day.requests for day in days):
        return TrafficShare(
            days=[],
            nothing=Nothing(
                reason="No agent of this project sent a request through the router in this time.",
                next_step="Connect an agent on the router page.",
                screen_path="/router",
            ),
        )
    first = next(day for day in days if day.requests)
    return TrafficShare(days=days, begins=_first(asked, first.start, "The first request"))


# --- How good the answers are ----------------------------------------------------------------------


def quality(
    asked: Asked, monitoring: Monitoring, found: Requests, starts: Sequence[NewStart]
) -> Quality:
    points = monitoring.points(asked.line_id, TrafficKind.QUALITY, limit=MOST_POINTS)
    if not points:
        return Quality(days=[], nothing=_why_no_quality(asked, monitoring))
    by_version: dict[str, dict[datetime, TrafficPoint]] = defaultdict(dict)
    for point in points:
        if point.version_id and asked.since < point.until <= asked.until:
            by_version[point.version_id][point.until] = point
    group = _groups(starts, TrafficKind.QUALITY)
    days = [
        _quality_day(point, version_id, until, group(until), found)
        for version_id, known in by_version.items()
        for until, point in _each_day(known)
    ]
    if not days:
        return Quality(days=[], nothing=Nothing(reason="No live answer was scored in this time."))
    oldest = min(point.since for point in points)
    return Quality(days=days, begins=_first(asked, oldest, "The first scored answers"))


def _quality_day(
    point: TrafficPoint | None, version_id: str, until: datetime, group: int, found: Requests
) -> QualityDay:
    day = until - DAY
    if point is None:
        return _quality_gap(version_id, until, group, "Nothing was measured on this day.")
    if found.is_known and found.of_version(version_id, day) == 0:
        return _quality_gap(version_id, until, group, "No request came on this day.")
    # A version has no answers from before its first request, whatever the days are that count.
    used = [
        since
        for since in _days_between(point.since, point.until)
        if found.of_version(version_id, since)
    ]
    has_value = point.state is not PointState.NOT_RUN and point.size > 0
    return QualityDay(
        version_id=version_id,
        since=used[0] if used else point.since,
        until=until,
        good=point.good,
        size=point.size,
        not_scored=point.not_scored,
        rate=point.rate if has_value else None,
        low=point.low if has_value else None,
        high=point.high if has_value else None,
        state=point.state.value,
        reason=point.reason,
        group=group,
    )


def _quality_gap(version_id: str, until: datetime, group: int, reason: str) -> QualityDay:
    return QualityDay(
        version_id=version_id,
        since=until - DAY,
        until=until,
        good=0,
        size=0,
        not_scored=0,
        rate=None,
        low=None,
        high=None,
        state="gap",
        reason=reason,
        group=group,
    )


def _why_no_quality(asked: Asked, monitoring: Monitoring) -> Nothing:
    page = f"/monitoring/lines/{asked.line_id}/traffic"
    watch = monitoring.traffic(asked.line_id)
    if not watch.sample.is_on:
        return Nothing(
            reason="No live answer is scored, because the live sample is off.",
            next_step="Turn the live sample on, and set a budget for it.",
            screen_path=page,
        )
    if watch.scoring_problem is not None:
        return Nothing(
            reason=watch.scoring_problem, next_step=watch.scoring_next_step, screen_path=page
        )
    return Nothing(
        reason="No live answer was scored yet. A day is looked at after it has ended.",
        screen_path=page,
    )


# --- What people ask -------------------------------------------------------------------------------


def drift(asked: Asked, monitoring: Monitoring, starts: Sequence[NewStart]) -> Drift:
    points = monitoring.points(asked.line_id, TrafficKind.INPUTS, limit=MOST_POINTS)
    group = _groups(starts, TrafficKind.INPUTS)
    known = {it.until: it for it in points if asked.since < it.until <= asked.until}
    if not known:
        return Drift(
            days=[],
            nothing=Nothing(
                reason="The questions of this time were not compared with anything. That needs a "
                "live version that answers through the router.",
                screen_path=f"/monitoring/lines/{asked.line_id}/traffic",
            ),
        )
    days = [_drift_day(point, until, group(until)) for until, point in _each_day(known)]
    oldest = min(point.since for point in points)
    return Drift(days=days, begins=_first(asked, oldest, "The first compared questions"))


def _drift_day(point: TrafficPoint | None, until: datetime, group: int) -> DriftDay:
    if point is None:
        return DriftDay(
            since=until - DAY,
            until=until,
            size=0,
            change=None,
            state="gap",
            reason="Nothing was measured on this day.",
            group=group,
        )
    moved = max((abs(it.share - it.start_share) for it in point.moves), default=0.0)
    return DriftDay(
        since=point.since,
        until=until,
        size=point.size,
        change=None if point.state in _NO_VALUE else moved,
        state=point.state.value,
        reason=point.reason,
        group=group,
    )


# --- What it was worth -----------------------------------------------------------------------------


def savings(asked: Asked, value: Value) -> Savings:
    baseline = value.settings.baseline
    if baseline is None:
        return Savings(
            days=[],
            nothing=Nothing(
                reason="Nobody has chosen the model that the savings are measured against.",
                next_step="Choose it on the home page.",
                screen_path="/",
            ),
        )
    days = [
        SavingsDay(
            start=days.start,
            end=days.end,
            requests=sums.requests,
            compared=sums.compared,
            would_cost=_money(sums.would_cost, sums, value.currency),
            did_cost=_money(sums.did_cost, sums, value.currency),
            saving=_money(sums.saving, sums, value.currency),
        )
        for days, sums in value.steps
    ]
    notes = [note.text for note in notes_of(value)]
    first = next((day for day in days if day.saving is not None), None)
    if first is None:
        without = value.total.left_out[LeftOut.NO_BASELINE_PRICE]
        return Savings(
            days=[],
            baseline=baseline.model,
            notes=notes,
            nothing=Nothing(
                reason="No request of this time can be compared with the baseline."
                if value.total.requests
                else "This model line answered no request in this time.",
                next_step="Add the price of the baseline in the price book." if without else None,
                screen_path="/pricing" if without else None,
            ),
        )
    return Savings(
        days=days,
        baseline=baseline.model,
        notes=notes,
        begins=_first(asked, first.start, "The first saving"),
    )


def _money(picos: int, sums: Sums, currency: str | None) -> Money | None:
    if currency is None or not sums.is_compared:
        return None
    amount = pricing.Money.from_picos(picos, currency).rounded()
    return Money(amount_micros=amount.micros, currency=currency)


# --- Where the numbers begin -----------------------------------------------------------------------


def removed_by_rule(audit: Audit, project_id: str) -> Mapping[PanelName, DataBegins]:
    """What a time limit has removed from this project. The newest entry counts."""
    found: dict[PanelName, DataBegins] = {}
    names: Sequence[PanelName] = ("quality", "drift", "traffic", "savings")
    of_project = AuditFilter(action=REMOVED, project_id=project_id)
    for entry in audit.search(of_project, limit=200).entries:
        for name in names:
            before, days = entry.details.get("before"), entry.details.get("rule_days")
            if entry.details.get("what") == name and name not in found and before is not None:
                found[name] = DataBegins(
                    at=datetime.fromisoformat(str(before)),
                    reason=f"Older numbers were removed after {days} days, by the rule for them.",
                    was_removed=True,
                )
    return found


def _first(asked: Asked, at: datetime, what: str) -> DataBegins | None:
    if at <= asked.since:
        return None
    return DataBegins(at=at, reason=f"{what} came on this day.", was_removed=False)


# --- Days ------------------------------------------------------------------------------------------


def _groups(starts: Sequence[NewStart], kind: TrafficKind) -> Callable[[datetime], int]:
    """How many new starts there were until a day. A new one ends what can be compared."""
    of_kind = [it for it in starts if it.kind is kind]
    return lambda until: sum(it.holds_for(until) for it in of_kind)


def _each_day(
    known: Mapping[datetime, TrafficPoint],
) -> Iterable[tuple[datetime, TrafficPoint | None]]:
    """Every day from the first to the last one, so that a missing day leaves a gap."""
    until, last = midnight(min(known)), max(known)
    while until <= last:
        yield until, known.get(until)
        until += DAY


def _days_between(since: datetime, until: datetime) -> Iterable[datetime]:
    day = midnight(since)
    while day < until:
        yield day
        day += DAY

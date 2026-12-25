"""Watches the live traffic of each model line: what people ask, and how good the answers are.

What people ask comes from the log of the router. It holds no text and costs nothing. How good
the answers are needs stored requests, a reference and a judge, so it costs money and is off
until somebody turns it on.

The work is done once for each whole day. After a crash it goes on where it was: a day is
counted and compared in one step, and the same answers are drawn again.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

from pydantic import TypeAdapter
from sqlalchemy import delete
from sqlalchemy.orm import Session

from nx_engine.contracts.cost import Budget, BudgetScope
from nx_engine.contracts.llm import CancelToken
from nx_engine.contracts.monitoring import (
    DEFAULT_LIMIT,
    TOPIC_TRAFFIC,
    AlertKind,
    ExpectedChange,
    InputKind,
    LiveSampleNotValidError,
    LiveSampleSettings,
    PointState,
    TrafficKind,
    TrafficPoint,
    TrafficWatch,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.projects import ModelLine
from nx_engine.contracts.registry import Version
from nx_engine.contracts.security import Actor, AuditCategory
from nx_engine.core.ids import new_id
from nx_engine.modules.monitoring.alerts import Alerts, Problem
from nx_engine.modules.monitoring.comparisons import (
    ANSWERS_USERS,
    Comparisons,
    LiveParts,
    StartCause,
    Stop,
    day_of,
    last_whole_day,
    newest_point,
    open_start,
    point_row,
    reason_of,
    to_start,
)
from nx_engine.modules.monitoring.inputs import Inputs
from nx_engine.modules.monitoring.models import ExpectedRow, LiveSampleRow, TrafficRow
from nx_engine.modules.monitoring.ports import one_line
from nx_engine.modules.monitoring.quality import WAITING, Quality, job_id
from nx_engine.modules.monitoring.traffic import DAY

TICK_SECONDS = 60.0
TRY_AGAIN = timedelta(hours=1)
"""After a problem, such as a budget that is used up (proposed)."""
LONGEST_EXPECTATION = timedelta(days=366)
MOST_A_DAY = 1000
_SETTINGS = TypeAdapter(LiveSampleSettings)


class LiveTraffic:
    def __init__(self, parts: LiveParts, alerts: Alerts) -> None:
        self._parts = parts
        self._session = parts.session
        self._read = parts.read_session
        self._now = parts.clock
        self._alerts = alerts
        self._rest_until: dict[tuple[str, TrafficKind], datetime] = {}
        self._told: dict[tuple[str, AlertKind], tuple[datetime, str]] = {}
        self._closing = CancelToken()
        self._comparisons = Comparisons(parts)
        self._inputs = Inputs(parts, alerts, self._comparisons)
        self._quality = Quality(parts, alerts, self._comparisons, self._closing)
        self.wake: Callable[[], None] = lambda: None

    def close(self) -> None:
        self._closing.cancel()

    # The clockwork

    def tick(self) -> None:
        for project in self._parts.projects.list_projects():
            for line in self._parts.projects.list_lines(project.id):
                if self._closing.cancelled:
                    return
                live = self._live(line.id)
                if live:
                    self._look_at(line, live)
                else:
                    kinds = [AlertKind.INPUTS_CHANGED, AlertKind.INPUTS_NOT_READ]
                    kinds.append(AlertKind.QUALITY_NOT_SCORED)
                    self._alerts.end(line.id, kinds, "No version answers real users any more.")

    def _live(self, line_id: str) -> Sequence[Version]:
        return self._parts.registry.list_versions(line_id, statuses=ANSWERS_USERS).items

    def _look_at(self, line: ModelLine, live: Sequence[Version]) -> None:
        if not self._rests(line.id, TrafficKind.INPUTS):
            try:
                self._inputs.look_at(line)
            except Exception as error:
                stop = reason_of(error, "The requests of %s could not be read", line.id)
                self._rest(line.id, TrafficKind.INPUTS)
                self._tell_once_a_day(
                    Problem(
                        kind=AlertKind.INPUTS_NOT_READ,
                        title=f"{line.name}: the live requests could not be read",
                        detail=f"Nobody knows whether people ask something else now. {stop.reason}",
                        next_step=stop.next_step,
                        line_id=line.id,
                    )
                )
            else:
                reason = "The requests can be read again."
                self._alerts.end(line.id, [AlertKind.INPUTS_NOT_READ], reason)
        if not self._rests(line.id, TrafficKind.QUALITY):
            try:
                stopped = self._quality.look_at(line, live)
            except Exception as error:
                stopped = reason_of(error, "The answers of %s could not be scored", line.id)
            if stopped is not None and not self._closing.cancelled:
                self._quality_stopped(line, live, stopped)

    def _rests(self, line_id: str, kind: TrafficKind) -> bool:
        until = self._rest_until.get((line_id, kind))
        # A clock that was set back must not stop the work for longer.
        return until is not None and until - TRY_AGAIN <= self._now() < until

    def _rest(self, line_id: str, kind: TrafficKind) -> None:
        self._rest_until[line_id, kind] = self._now() + TRY_AGAIN

    def _tell_once_a_day(self, problem: Problem) -> None:
        """It is tried again every hour, and an alert counts days."""
        key, today = (problem.subject, problem.kind), day_of(self._now())
        if self._told.get(key) != (today, problem.detail):
            self._told[key] = (today, problem.detail)
            self._alerts.raise_alert(problem)

    def _quality_stopped(self, line: ModelLine, live: Sequence[Version], stop: Stop) -> None:
        """A gap in the comparison is shown as a gap, and gives an alert."""
        self._rest(line.id, TrafficKind.QUALITY)
        end = last_whole_day(self._now())
        with self._session() as session:
            for version in live:
                old = point_row(session, line.id, TrafficKind.QUALITY, version.id, end)
                if old is not None:
                    continue
                self._comparisons.keep_point(
                    session,
                    line.id,
                    TrafficPoint(
                        kind=TrafficKind.QUALITY,
                        version_id=version.id,
                        version_name=version.name,
                        since=end - DAY,
                        until=end,
                        size=0,
                        state=PointState.NOT_RUN,
                        reason=stop.reason,
                    ),
                )
            self._tell_once_a_day(
                Problem(
                    kind=AlertKind.QUALITY_NOT_SCORED,
                    title=f"{line.name}: the live answers were not scored",
                    detail=f"Nobody knows whether they got worse. {stop.reason}",
                    next_step=stop.next_step,
                    line_id=line.id,
                )
            )

    # What people decide

    def set_sample(
        self, line_id: str, settings: LiveSampleSettings, budget: Money | None, *, actor: Actor
    ) -> None:
        line = self._parts.projects.require_writable(line_id)
        _check_settings(settings)
        if settings.is_on:
            stop = self._quality.stopped(line_id, needs_budget=budget is None)
            if stop is not None:
                raise LiveSampleNotValidError(stop.reason, next_step=stop.next_step)
        if budget is not None:
            if budget.micros <= 0:
                raise LiveSampleNotValidError(
                    "The budget has to be more than zero.",
                    next_step="Enter an amount for a month, or turn the sample off.",
                )
            self._parts.cost.set_budget(
                Budget(
                    name=f"Live sample of {line.name}",
                    scope=BudgetScope.JOB,
                    scope_id=job_id(line_id),
                    limit=budget,
                ),
                reason="Set together with the live sample of this model line.",
            )
        with self._session() as session:
            row = self._comparisons.row(session, line)
            was_on = _SETTINGS.validate_python(row.settings).is_on
            row.settings = _SETTINGS.dump_python(settings, mode="json")
            if settings.is_on and not was_on:
                row.drawn_until = last_whole_day(self._now()) - DAY  # yesterday is scored at once
            if not settings.is_on:
                session.execute(
                    delete(LiveSampleRow).where(
                        LiveSampleRow.line_id == line_id, LiveSampleRow.result == WAITING
                    )
                )
                reason = "The live sample was turned off."
                self._alerts.end(line_id, [AlertKind.QUALITY_NOT_SCORED], reason)
            by_task = (f"{task}: {rate:.2%}" for task, rate in settings.task_rates.items())
            details: dict[str, str | int | bool | None] = {
                "is_on": settings.is_on,
                "rate": f"{settings.rate:.2%}",
                "task_rates": one_line(", ".join(by_task)),
                "most_a_day": settings.most_a_day,
                "budget": None if budget is None else budget.show(),
            }
            self._parts.audit.record(
                "monitoring.live_sample_changed",
                "model_line",
                line_id,
                details,
                category=AuditCategory.POLICY_CHANGE,
                project_id=line.project_id,
                actor=actor,
                session=session,
            )
            self._parts.publish(TOPIC_TRAFFIC, {"line_id": line_id})
        self._rest_until.pop((line_id, TrafficKind.QUALITY), None)
        self.wake()

    def expect(
        self,
        line_id: str,
        kinds: Sequence[InputKind],
        until: datetime,
        reason: str,
        *,
        actor: Actor,
    ) -> None:
        """A campaign or a season. Until its last day such a change makes no alert."""
        line = self._parts.projects.require_writable(line_id)
        now = self._now()
        if not kinds or not reason.strip():
            raise LiveSampleNotValidError(
                "An expected change needs a reason, and at least one thing that changes.",
                next_step="Write what is going on, for example the name of the campaign.",
            )
        if not now < until <= now + LONGEST_EXPECTATION:
            raise LiveSampleNotValidError(
                "The last day has to be in the future, and at most a year away.",
                next_step="Choose another day. For a change that stays, start the comparison anew.",
            )
        with self._session() as session:
            row = ExpectedRow(
                id=new_id(),
                line_id=line_id,
                kinds=[it.value for it in InputKind if it in kinds],
                reason=reason.strip(),
                set_at=now,
                set_by=actor.name,
                until=until,
            )
            session.add(row)
            session.flush()
            self._record_decision(session, line, "monitoring.change_expected", actor, row)
            self._inputs.compare_again(session, line)

    def end_expected(self, line_id: str, expected_id: str, *, actor: Actor) -> None:
        line = self._parts.projects.require_writable(line_id)
        with self._session() as session:
            row = session.get(ExpectedRow, expected_id)
            if row is None or row.line_id != line_id or row.until <= self._now():
                return
            row.until = self._now()
            session.flush()
            self._record_decision(session, line, "monitoring.expected_change_ended", actor, row)
            self._inputs.compare_again(session, line)

    def _record_decision(
        self, session: Session, line: ModelLine, action: str, actor: Actor, row: ExpectedRow
    ) -> None:
        details = {
            "kinds": ", ".join(row.kinds),
            "reason": one_line(row.reason),
            "until": row.until.isoformat(),
        }
        self._parts.audit.record(
            action,
            "model_line",
            line.id,
            details,
            category=AuditCategory.POLICY_CHANGE,
            project_id=line.project_id,
            actor=actor,
            session=session,
        )

    def start_anew(self, line_id: str, kind: TrafficKind, reason: str, *, actor: Actor) -> None:
        """What is normal has changed for good. The next whole weeks are the new start."""
        line = self._parts.projects.require_writable(line_id)
        if not reason.strip():
            raise LiveSampleNotValidError(
                "A new start needs a reason.",
                next_step="Write why the old start says nothing any more.",
            )
        with self._session() as session:
            start = open_start(session, line_id, kind)
            if start is not None:
                start.ended_at = self._now()
                session.flush()
            today = day_of(self._now())
            self._comparisons.new_start(
                session, line_id, kind, today, reason.strip(), StartCause.BY_HAND
            )
            self._parts.audit.record(
                "monitoring.comparison_restarted",
                "model_line",
                line_id,
                {"kind": kind.value, "reason": one_line(reason)},
                category=AuditCategory.POLICY_CHANGE,
                project_id=line.project_id,
                actor=actor,
                session=session,
            )
            ended = "Somebody started the comparison anew."
            if kind is TrafficKind.INPUTS:
                self._alerts.end(line_id, [AlertKind.INPUTS_CHANGED], ended)
                self._inputs.compare_again(session, line)
            else:
                for version in self._live(line_id):
                    self._alerts.end(version.id, [AlertKind.QUALITY_FELL], ended)
            self._parts.publish(TOPIC_TRAFFIC, {"line_id": line_id})

    # What the screens show

    def watch(self, line: ModelLine) -> TrafficWatch:
        live = self._live(line.id)
        with self._read() as session:
            row = session.get(TrafficRow, line.id)
            inputs = newest_point(session, line.id, TrafficKind.INPUTS, "")
            quality = [
                newest_point(session, line.id, TrafficKind.QUALITY, version.id) for version in live
            ]
            starts = {kind: open_start(session, line.id, kind) for kind in TrafficKind}
            expected = tuple(_to_expected(it) for it in self._inputs.expected(session, line.id))
        settings = LiveSampleSettings() if row is None else _SETTINGS.validate_python(row.settings)
        stop = self._quality.stopped(line.id)
        budget = self._quality.budget(line.id)
        return TrafficWatch(
            line_id=line.id,
            line_name=line.name,
            project_id=line.project_id,
            inputs=inputs,
            inputs_start=to_start(starts[TrafficKind.INPUTS]),
            words_problem=self._inputs.words_problem(line.id),
            quality=tuple(it for it in quality if it is not None),
            quality_start=to_start(starts[TrafficKind.QUALITY]),
            sample=settings,
            scoring_problem=None if stop is None else stop.reason,
            scoring_next_step=None if stop is None else stop.next_step,
            waiting=self._quality.count_waiting(line.id),
            budget=None if budget is None else budget.limit,
            spent=None if budget is None else budget.spent,
            expected=expected,
        )

    def points(
        self,
        line_id: str,
        kind: TrafficKind,
        *,
        version_id: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> list[TrafficPoint]:
        return self._comparisons.points(line_id, kind, version_id=version_id, limit=limit)


def _check_settings(settings: LiveSampleSettings) -> None:
    rates = [settings.rate, *settings.task_rates.values()]
    if not all(0 <= rate <= 1 for rate in rates) or not any(rates):
        raise LiveSampleNotValidError(
            "Each share has to be from 0% to 100%, and at least one more than 0%.",
            next_step="Enter the share of the requests that is drawn.",
        )
    if not 1 <= settings.most_a_day <= MOST_A_DAY:
        raise LiveSampleNotValidError(
            f"At most {MOST_A_DAY:,} answers a day can be drawn, and at least one.",
            next_step="Enter another number.",
        )


def _to_expected(row: ExpectedRow) -> ExpectedChange:
    return ExpectedChange(
        id=row.id,
        kinds=tuple(InputKind(it) for it in row.kinds),
        reason=row.reason,
        until=row.until,
        set_at=row.set_at,
        set_by=row.set_by,
    )

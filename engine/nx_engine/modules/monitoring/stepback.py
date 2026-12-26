"""Steps back from a live version that clearly fails (MON-6).

``tick`` looks at the last minutes of each live version. When one clearly fails, something that a
person has approved before takes over: the version that was live before, and after it the next
model of the routing policy. Then nothing goes forward again until a person has looked. While
that is open, the app only steps further back, so a value that jumps around a limit cannot move
the traffic back and forth.

Each step is stored before it is taken. After a crash the app finds it and goes on.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.monitoring import (
    TOPIC_STEP_BACK,
    AlertKind,
    BackStep,
    BackStepState,
    CheckFinding,
    CheckState,
    FailureCause,
    FailureRule,
    HealthState,
    LiveCheck,
    LiveHealth,
    StepBack,
    StepBackNotFoundError,
    StepBackRules,
    StepBackState,
    StepBackTo,
    StepBackWatch,
    TrafficKind,
)
from nx_engine.contracts.projects import (
    LineEvent,
    ModelLine,
    Outcome,
    Projects,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.registry import Registry, Version, VersionStatus
from nx_engine.contracts.router import (
    MAX_LIMIT,
    DecisionFilter,
    GatewayState,
    Rollout,
    Router,
    RouteRequest,
    Verdict,
)
from nx_engine.contracts.security import THE_APP, Actor, Audit, AuditCategory, AuditResult
from nx_engine.contracts.serving import EndpointState, Purpose, Serving, SwitchState
from nx_engine.core.errors import ConflictError, InvalidError
from nx_engine.core.ids import new_id
from nx_engine.modules.monitoring import failures
from nx_engine.modules.monitoring.alerts import Alerts, Problem
from nx_engine.modules.monitoring.comparisons import ANSWERS_USERS, Stop, newest_point, reason_of
from nx_engine.modules.monitoring.failures import FailureLog, Figures, Finding, Other
from nx_engine.modules.monitoring.models import BackStepRow, StepBackRow, StepBackRulesRow
from nx_engine.modules.monitoring.ports import Clock, OpenSession, Publish, one_line

_log = logging.getLogger(__name__)

TICK_SECONDS = 30.0
NOT_SEEN_FOR = timedelta(minutes=10)
"""After this without figures there is an alert (proposed)."""
STOPPED_AFTER = timedelta(minutes=5)
SWITCH_LIMIT = timedelta(minutes=15)
"""When the version before has not taken over by then, the next model is used (proposed)."""
DAY = timedelta(days=1)
EVER = datetime(1970, 1, 1, tzinfo=UTC)
MOST_KINDS = 50
"""So many kinds of requests are asked about, to see who else would answer."""
MOST_WAYS = 3
_RULES = TypeAdapter(StepBackRules)
_TRIGGER = Trigger(kind=TriggerKind.SCHEDULE, name="The watch over the live versions")
_LOADS = (SwitchState.WAITING, SwitchState.STARTING, SwitchState.CHECKING)
_UP = (EndpointState.STARTING, EndpointState.READY, EndpointState.DRAINING)


@dataclass(frozen=True, slots=True, kw_only=True)
class StepBackParts:
    session: OpenSession
    read_session: OpenSession
    projects: Projects
    registry: Registry
    router: Router
    serving: Serving
    audit: Audit
    publish: Publish
    clock: Clock
    as_the_app: Callable[[], AbstractContextManager[object]]
    """What other modules do inside of it is not written down in the name of the user."""
    checks: Callable[[str], Sequence[LiveCheck]]
    """The newest checks of a version."""
    check_again: Callable[[Version], None]


@dataclass(slots=True)
class _Seen:
    """One version that real users get answers from, in this look."""

    line: ModelLine
    version: Version
    rules: StepBackRules
    figures: Figures | None = None
    lately: Figures | None = None
    stopped: str | None = None
    """Why no model server runs it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _Way:
    to: StepBackTo
    name: str
    version_id: str | None = None
    model_ids: tuple[str, ...] = ()
    passed_over: str | None = None
    """Why a better way was not possible."""


@dataclass(frozen=True, slots=True)
class _LastLook:
    at: datetime
    versions: tuple[LiveHealth, ...]
    problem: Stop | None


class StepBacks:
    def __init__(self, parts: StepBackParts, alerts: Alerts) -> None:
        self._parts = parts
        self._session = parts.session
        self._read = parts.read_session
        self._now = parts.clock
        self._alerts = alerts
        self._lock = threading.RLock()
        self._started = parts.clock()
        """What went wrong before the app was closed says nothing about the servers of today."""
        self._stopped_since: dict[str, datetime] = {}
        self._not_seen_since: dict[str, datetime] = {}
        self._told: set[str] = set()
        self._last: dict[str, _LastLook] = {}
        self._log: FailureLog | None = None
        self.wake: Callable[[], None] = lambda: None

    # The clockwork

    def tick(self) -> None:
        with self._lock:
            now = self._now()
            seen = [
                it
                for project in self._parts.projects.list_projects()
                for it in self._live(project.id)
            ]
            problem = self._measure(seen, now) if seen else None
            by_line: dict[str, list[_Seen]] = {}
            for it in seen:
                by_line.setdefault(it.line.id, []).append(it)
            self._forget_those_that_left(by_line)
            for line_id in dict.fromkeys([*by_line, *self._open_lines()]):
                own = by_line.get(line_id, [])
                others = [it for it in seen if it.line.id != line_id]
                try:
                    self._look_at(line_id, own, others, problem, now)
                except Exception as error:
                    stop = _reason_of(error, "The versions of %s could not be watched", line_id)
                    self._cannot_see(line_id, own, stop, now)

    def _open_lines(self) -> list[str]:
        with self._read() as session:
            query = select(StepBackRow.line_id).where(StepBackRow.closed_at.is_(None))
            return list(session.scalars(query))

    def _forget_those_that_left(self, by_line: Collection[str]) -> None:
        for line_id in [it for it in self._last if it not in by_line]:
            del self._last[line_id]
        kind = AlertKind.FAILURES_NOT_SEEN
        for alert in self._alerts.list_alerts(line_id=None, only_open=True, limit=500):
            if alert.kind is kind and alert.line_id not in by_line:
                self._alerts.end(alert.line_id or "", [kind], "No version answers real users.")

    def _live(self, project_id: str) -> list[_Seen]:
        return [
            _Seen(line, version, self.rules(line.id))
            for line in self._parts.projects.list_lines(project_id)
            for version in self._parts.registry.list_versions(line.id, statuses=ANSWERS_USERS).items
        ]

    def _measure(self, seen: Sequence[_Seen], now: datetime) -> Stop | None:
        """How each version has answered. Returns why that cannot be seen."""
        self._log = None
        problem = None
        try:
            for it in seen:
                it.stopped = self._not_running(it, now)
        except Exception as error:
            problem = _reason_of(
                error, "The model servers of %s could not be seen", "live versions"
            )
        try:
            gateway = self._parts.router.status()
            if gateway.state is not GatewayState.RUNNING or gateway.log_problem:
                return Stop(
                    gateway.log_problem or f"The gateway does not run. {gateway.reason}",
                    gateway.next_step or "Open the router, and look at the gateway.",
                )
            longest = timedelta(minutes=max(it.rules.minutes for it in seen))
            self._log = failures.read_failures(self._parts.router, now - longest, now)
            for it in seen:
                self._count(it, self._log, now)
        except Exception as error:
            return _reason_of(error, "The requests of %s could not be counted", "live versions")
        return problem

    def _count(self, it: _Seen, log: FailureLog, now: datetime) -> None:
        window = timedelta(minutes=it.rules.minutes)
        since = max(now - window, self._started, self._evidence_since(it, now))
        router, version_id = self._parts.router, it.version.id
        it.figures = failures.figures_of(router, log, version_id, since, now)
        # What is over already needs no other model.
        it.lately = failures.figures_of(router, log, version_id, max(since, now - window / 3), now)

    def _evidence_since(self, it: _Seen, now: datetime) -> datetime:
        """What was seen before a person decided, or before the last step, does not count again."""
        with self._read() as session:
            closed = session.scalars(
                select(StepBackRow.closed_at)
                .where(StepBackRow.line_id == it.line.id, StepBackRow.closed_at.is_not(None))
                .order_by(StepBackRow.closed_at.desc())
                .limit(1)
            ).first()
            open_ = _open_row(session, it.line.id)
            steps = [] if open_ is None else _steps(session, open_.id)
        ends = [step.ended_at for step in steps if step.state == BackStepState.DONE]
        moments = [it.version.status_changed_at, *(at for at in (closed, *ends) if at is not None)]
        # After the clock of the computer was set back, some of them are in the future.
        return max((at for at in moments if at <= now), default=EVER)

    def _not_running(self, it: _Seen, now: datetime) -> str | None:
        """Why no model server runs this version, once that lasts."""
        serving, version = self._parts.serving, it.version
        own = [
            endpoint
            for endpoint in serving.endpoints(line_id=it.line.id)
            if endpoint.model.version_id == version.id and endpoint.purpose is Purpose.PRODUCTION
        ]
        failed = next((it for it in own if it.state is EndpointState.FAILED), None)
        is_up = any(endpoint.state in _UP for endpoint in own)
        is_gone = version.status is VersionStatus.LIVE and serving.route(it.line.id) is None
        if version.held is not None or is_up or not (failed or is_gone):
            self._stopped_since.pop(version.id, None)
            return None
        since = self._stopped_since.setdefault(version.id, now)
        if now - since < failures.LASTS:
            return None
        return (failed and failed.reason) or "It could not be started, or it was stopped."

    # One line

    def _look_at(
        self,
        line_id: str,
        own: Sequence[_Seen],
        others: Sequence[_Seen],
        problem: Stop | None,
        now: datetime,
    ) -> None:
        if self._go_on(line_id) in (BackStepState.RUNNING, BackStepState.DONE):
            return  # Something else answers, or starts now. The next look counts from there.
        open_ = self._open(line_id)
        if open_ is not None and (decision := self._decision_of_a_person(open_)):
            self._close(open_, decision, THE_APP)
            return  # What was counted until now is about what was there before.
        findings: list[tuple[_Seen, Finding]] = []
        rows = []
        for it in own:
            finding = None if it.version.held else self._finding(it, others, now)
            if finding is not None:
                findings.append((it, finding))
            rows.append(_to_health(it, finding, now))
        self._last[line_id] = _LastLook(now, tuple(rows), problem)
        # A new version that has only a part of the traffic goes first.
        findings.sort(key=lambda found: found[0].version.status is VersionStatus.LIVE)
        for it, finding in findings[:1]:
            self._step_back(it, finding)
        for it in own:
            if it.version.held is not None:
                self._look_at_the_next_model(it, now)
        if problem is None:
            self._can_see(line_id)
        else:
            self._cannot_see(line_id, own, problem, now)

    def _look_at_the_next_model(self, it: _Seen, now: datetime) -> None:
        """What answers instead can fail as well. It is the last one, so only an alert is left."""
        held = [
            step
            for step in self._steps_of(it.line.id)
            if step.version_id == it.version.id and step.way == StepBackTo.NEXT_MODEL
        ]
        if not held or held[-1].ended_at is None or self._log is None:
            return
        window = timedelta(minutes=it.rules.minutes)
        since = max(now - window, self._started, held[-1].ended_at)
        for model_id in held[-1].to_model_ids:
            now_, lately = (
                failures.figures_of(
                    self._parts.router, self._log, model_id, begin, now, is_ours=False
                )
                for begin in (since, max(since, now - window / 3))
            )
            finding = failures.by_errors(it.rules, now_, lately)
            if finding is not None:
                name = self._parts.router.get_target(model_id).name
                why = "It was the last way back that the app has."
                self._only_alert(it.line, model_id, f"“{name}”", finding, why)

    def _finding(self, it: _Seen, others: Sequence[_Seen], now: datetime) -> Finding | None:
        compared = [
            Other(f"{one.line.name}, {one.version.name}", one.figures)
            for one in others
            if one.figures is not None
        ]
        if it.stopped is not None:
            same = [f"{one.line.name}, {one.version.name}" for one in others if one.stopped]
            detail = f"Its model server stopped. {it.stopped} The version itself may be fine."
            if same:
                detail = f"{failures.at_the_same_time(same)} {it.stopped}"
            return Finding(
                rule=FailureRule.NOT_RUNNING,
                reason=f"No model server runs it any more. {it.stopped}",
                cause=FailureCause.COMPUTER if same else FailureCause.SERVER,
                cause_detail=detail,
            )
        if it.figures is not None and it.lately is not None:
            found = failures.by_errors(it.rules, it.figures, it.lately, compared)
            found = found or failures.by_latency(it.rules, it.figures, it.lately, compared)
            if found is not None:
                return found
        return self._worse_answers(it, now)

    def _worse_answers(self, it: _Seen, now: datetime) -> Finding | None:
        since = self._evidence_since(it, now)
        with self._read() as session:
            point = newest_point(session, it.line.id, TrafficKind.QUALITY, it.version.id)
        if point is not None and point.since >= since:
            found = failures.by_live_answers(point, it.rules)
            if found is not None:
                return found
        checks = [
            check
            for check in self._parts.checks(it.version.id)
            if check.ended_at is None or check.ended_at >= since
        ]
        ended = [it for it in checks if it.state in (CheckState.FINE, CheckState.WORSE)]
        if not ended:
            return None
        part = failures.fell_in_check(ended[0], it.rules)
        if part is None:
            return None
        if len(ended) > 1 and failures.fell_in_check(ended[1], it.rules) is not None:
            return failures.by_checks(part)
        if checks[0].id == ended[0].id:
            # One bad test can be chance. A second one says whether it is.
            self._parts.check_again(it.version)
        return None

    # Taking a step

    def _step_back(self, it: _Seen, finding: Finding) -> None:
        for _ in range(MOST_WAYS):
            way = self._way(it, finding)
            if isinstance(way, str):
                self._only_alert(it.line, it.version.id, it.version.name, finding, way)
                return
            step = self._begin(it.line, it.version.id, it.version.name, finding, way)
            if self._take(step) is not BackStepState.FAILED:
                return

    def _way(self, it: _Seen, finding: Finding) -> _Way | str:
        """The next thing that can answer instead, or why there is none."""
        line, version = it.line, it.version
        if not it.rules.is_on:
            return f"Somebody turned the step back off: {it.rules.off_reason}"
        if finding.cause is FailureCause.LOAD:
            return (
                "Another version on this computer would get as many requests. The gateway sends "
                "what this one refuses to the next model of the policy."
            )
        steps = self._steps_of(line.id)
        failed = {
            StepBackTo(step.way): step.problem or "It could not take over."
            for step in steps
            if step.version_id == version.id and step.state == BackStepState.FAILED
        }
        passed: list[str] = []
        if version.status is VersionStatus.CANARY:
            moves = self._moves_to(version)
            if moves and StepBackTo.BEFORE_THE_MOVE not in failed:
                before = self._parts.router.get_target(moves[0].from_target_id)
                return _Way(
                    to=StepBackTo.BEFORE_THE_MOVE,
                    name=before.name,
                    version_id=before.version_id,
                )
            passed.append(failed.get(StepBackTo.BEFORE_THE_MOVE, "No move to it is open."))
        else:
            found = self._version_before(line, finding, steps, failed)
            if isinstance(found, Version):
                return _Way(to=StepBackTo.LAST_GOOD_VERSION, name=found.name, version_id=found.id)
            passed.append(found)
        if StepBackTo.NEXT_MODEL in failed:
            return " ".join([*passed, failed[StepBackTo.NEXT_MODEL]])
        models = self._next_models(line, version)
        if isinstance(models, str):
            return " ".join([*passed, models])
        return _Way(
            to=StepBackTo.NEXT_MODEL,
            name=" and ".join(f"“{name}”" for name in models.values()),
            model_ids=tuple(models),
            passed_over=" ".join(passed),
        )

    def _version_before(
        self,
        line: ModelLine,
        finding: Finding,
        steps: Sequence[BackStepRow],
        failed: Mapping[StepBackTo, str],
    ) -> Version | str:
        if finding.cause is FailureCause.COMPUTER:
            return "An earlier version would run on the same computer, and fail as well."
        if StepBackTo.LAST_GOOD_VERSION in failed:
            return failed[StepBackTo.LAST_GOOD_VERSION]
        if any(
            (step.way, step.state) == (StepBackTo.LAST_GOOD_VERSION, BackStepState.DONE)
            for step in steps
        ):
            return "The version before this one has failed already."
        found = self._parts.registry.rollback_target(line.id)
        if found is None:
            return "No earlier version of this model line can take over."
        allowed = self._parts.registry.can_serve(found.id)
        if not allowed.allowed:
            return f"{found.name} may not take over. {' '.join(allowed.reasons)}"
        return found

    def _next_models(self, line: ModelLine, version: Version) -> dict[str, str] | str:
        """Who answers when this version is held back. Each kind of request of the last day needs
        somebody, because holding it back would stop those that have nobody else."""
        router, now = self._parts.router, self._now()
        page = router.list_decisions(
            DecisionFilter(line_id=line.id, since=now - DAY), limit=MAX_LIMIT
        )
        log = failures.read_failures(router, now - DAY, now)
        kinds: dict[RouteRequest, None] = dict.fromkeys(
            [
                *(it.request for it in log.failures if it.model_id == version.id),
                *(failures.request_of(entry) for entry in page.items),
            ]
        )
        if not kinds:
            return "No request came in the last day, so the app cannot see who else would answer."
        found: dict[str, str] = {}
        for request in list(kinds)[:MOST_KINDS]:
            other = next(
                (
                    it
                    for it in router.decide(request).candidates
                    if it.version_id != version.id
                    and it.verdict in (Verdict.CHOSEN, Verdict.NOT_NEEDED)
                ),
                None,
            )
            if other is None:
                task = "requests without a task" if request.task is None else f"“{request.task}”"
                agent = router.get_agent(request.agent_id).name
                return f"The routing policy has no other model for {task} of “{agent}”."
            found[other.target_id] = other.target_name
        return found

    def _moves_to(self, version: Version) -> list[Rollout]:
        targets = {
            target.id
            for target in self._parts.router.list_targets(line_id=version.line_id)
            if target.version_id == version.id
        } | {version.id}
        return [
            move
            for move in self._parts.router.list_rollouts(active_only=True)
            if move.to_target_id in targets
        ]

    def _begin(
        self,
        line: ModelLine,
        model_id: str,
        name: str,
        finding: Finding,
        way: _Way,
        *,
        problem: str | None = None,
    ) -> BackStepRow:
        now = self._now()
        live = self._parts.registry.live(line.id)
        with self._session() as session:
            row = _open_row(session, line.id)
            if row is None:
                row = StepBackRow(
                    id=new_id(),
                    line_id=line.id,
                    live_version_id=None if live is None else live.id,
                    opened_at=now,
                    closed_at=None,
                    closed_by=None,
                    close_reason=None,
                )
                session.add(row)
            row.state = StepBackState.MOVING if problem is None else StepBackState.ALERT_ONLY
            step = BackStepRow(
                id=new_id(),
                step_back_id=row.id,
                line_id=line.id,
                version_id=model_id,
                version_name=name,
                rule=finding.rule,
                reason=finding.reason,
                cause=finding.cause,
                cause_detail=finding.cause_detail,
                way=way.to,
                to_name=way.name,
                to_version_id=way.version_id,
                to_model_ids=list(way.model_ids),
                passed_over=way.passed_over,
                state=BackStepState.RUNNING if problem is None else BackStepState.FAILED,
                problem=problem,
                switch_id=None,
                started_at=now,
                ended_at=None if problem is None else now,
            )
            session.add(step)
            session.flush()
            action = "started" if problem is None else "impossible"
            self._record(session, f"monitoring.step_back_{action}", step, line.project_id)
            self._tell(row)
            self._alert(line)  # all at once, because the next look says nothing about this step
        self._write_run_log(step)
        return step

    def _only_alert(
        self, line: ModelLine, model_id: str, name: str, finding: Finding, why: str
    ) -> None:
        """Said once. The app looks again each time whether something else can answer now."""
        steps = self._steps_of(line.id)
        if steps and (steps[-1].version_id, steps[-1].way) == (model_id, StepBackTo.NOTHING):
            return
        self._begin(
            line, model_id, name, finding, _Way(to=StepBackTo.NOTHING, name=""), problem=why
        )

    def _take(self, step: BackStepRow) -> BackStepState:
        """Does what the step says. Doing it twice, after a crash, changes nothing more."""
        because = f"The app stepped back by itself. {step.reason}"
        try:
            if step.way == StepBackTo.NEXT_MODEL:
                self._parts.registry.hold_back(step.version_id, reason=because, actor=THE_APP)
            elif step.way == StepBackTo.BEFORE_THE_MOVE:
                version = self._parts.registry.get(step.version_id)
                with self._parts.as_the_app():
                    for move in self._moves_to(version):
                        self._parts.router.take_back(move.id, reason=because)
            else:
                with self._parts.as_the_app():
                    switch = self._parts.serving.switch(
                        step.line_id, step.to_version_id or "", allow_break=True, reason=because
                    )
                with self._session() as session:
                    session.get_one(BackStepRow, step.id).switch_id = switch.id
                step.switch_id = switch.id
                return self._follow(step)
        except Exception as error:
            stop = _reason_of(error, "A step back of %s failed", step.line_id)
            return self._end_step(step, stop.reason)
        return self._end_step(step)

    def _follow(self, step: BackStepRow) -> BackStepState:
        assert step.switch_id is not None
        switch = self._parts.serving.get_switch(step.switch_id)
        if switch.state is SwitchState.DONE:
            return self._end_step(step)
        if switch.state not in _LOADS:
            return self._end_step(step, switch.reason or "It did not start.")
        if self._now() - step.started_at <= SWITCH_LIMIT:
            return BackStepState.RUNNING
        minutes = round(SWITCH_LIMIT.total_seconds() / 60)
        return self._end_step(step, f"It did not start within {minutes} minutes.")

    def _go_on(self, line_id: str) -> BackStepState | None:
        """Goes on with the step that is not finished. None when there is none."""
        running = [it for it in self._steps_of(line_id) if it.state == BackStepState.RUNNING]
        if not running:
            return None
        step = running[-1]
        try:
            return self._take(step) if step.switch_id is None else self._follow(step)
        except Exception as error:
            stop = _reason_of(error, "A step back of %s could not be followed", line_id)
            return self._end_step(step, stop.reason)

    def _end_step(self, step: BackStepRow, problem: str | None = None) -> BackStepState:
        line = self._parts.projects.get_line(step.line_id)
        with self._session() as session:
            kept = session.get_one(BackStepRow, step.id)
            row = session.get_one(StepBackRow, kept.step_back_id)
            kept.ended_at = self._now()
            if problem is None:
                kept.state, row.state = BackStepState.DONE, StepBackState.STEPPED_BACK
                if kept.way == StepBackTo.LAST_GOOD_VERSION:
                    row.live_version_id = kept.to_version_id
            else:
                kept.state, row.state = BackStepState.FAILED, StepBackState.ALERT_ONLY
                kept.problem = f"{kept.to_name} could not take over. {problem}"
            session.flush()
            self._record(session, "monitoring.step_back_ended", kept, line.project_id)
            self._tell(row)
            self._alert(line)
        self._write_run_log(kept)
        return BackStepState(kept.state)

    # What a person decides

    def _decision_of_a_person(self, open_: StepBackRow) -> str | None:
        """What somebody did elsewhere in the app that settles this one."""
        live = self._parts.registry.live(open_.line_id)
        steps = self._steps_of(open_.line_id)
        if open_.live_version_id != (None if live is None else live.id):
            if live is None:
                return "No version of this model line is live any more."
            if all(step.to_version_id != live.id for step in steps):
                return f"{live.name} was released, and is live now."
            with self._session() as session:  # the switch took longer than the app waited
                session.get_one(StepBackRow, open_.id).live_version_id = live.id
        for step in steps:
            if (step.way, step.state) == (StepBackTo.NEXT_MODEL, BackStepState.DONE):
                version = self._parts.registry.get(step.version_id)
                if version.held is None and version.status in ANSWERS_USERS:
                    return f"Somebody let {version.name} answer again."
        return None

    def is_open(self, line_id: str) -> bool:
        """The app stepped back, and no person has looked yet."""
        return self._open(line_id) is not None

    def close(self, step_back_id: str, *, reason: str, let_answer: bool, actor: Actor) -> StepBack:
        """A person has looked. With ``let_answer``, the version that was held back gets
        requests again. What was seen until now does not count any more."""
        if not reason.strip():
            raise InvalidError(
                "Closing this needs a reason.", next_step="Write what you found or did."
            )
        with self._lock:
            with self._read() as session:
                row = session.get(StepBackRow, step_back_id)
            if row is None:
                raise StepBackNotFoundError
            if row.closed_at is None:
                if row.state == StepBackState.MOVING:
                    raise ConflictError(
                        "The app is moving the traffic now.",
                        next_step="Wait until the other version answers, then close this.",
                    )
                if let_answer:
                    for step in self._steps_of(row.line_id):
                        if (step.way, step.state) != (StepBackTo.NEXT_MODEL, BackStepState.DONE):
                            continue
                        if self._parts.registry.get(step.version_id).held is not None:
                            self._parts.registry.let_answer(
                                step.version_id, reason=reason, actor=actor
                            )
                self._close(row, reason.strip(), actor)
            self.wake()
            return self.get(step_back_id)

    def close_by_alert(self, line_id: str, *, reason: str, actor: Actor) -> None:
        """Closing the alert says the same as closing this: a person has looked."""
        open_ = self._open(line_id)
        if open_ is not None:
            self.close(open_.id, reason=reason, let_answer=False, actor=actor)

    def _close(self, row: StepBackRow, reason: str, actor: Actor) -> None:
        line = self._parts.projects.get_line(row.line_id)
        with self._session() as session:
            kept = session.get_one(StepBackRow, row.id)
            kept.state = StepBackState.CLOSED
            kept.closed_at, kept.closed_by, kept.close_reason = self._now(), actor.name, reason
            self._parts.audit.record(
                "monitoring.step_back_closed",
                "model_line",
                row.line_id,
                {"step_back_id": row.id, "reason": one_line(reason)},
                category=AuditCategory.DEPLOYMENT,
                project_id=line.project_id,
                actor=actor,
                session=session,
            )
            self._tell(kept)
            for alert in self._alerts.list_alerts(line_id=row.line_id, only_open=True, limit=500):
                if alert.kind is AlertKind.STEPPED_BACK:
                    self._alerts.close(alert.id, reason=reason, actor=actor)
        self._log_event(
            row.line_id,
            LineEvent(
                stage=Stage.MONITOR,
                summary="Somebody has looked at the step back."
                if actor != THE_APP
                else "The step back is settled.",
                trigger=_TRIGGER
                if actor == THE_APP
                else Trigger(kind=TriggerKind.USER, name=actor.name),
                result_path=_page(row.line_id),
                reason=reason,
            ),
        )

    # The rules

    def rules(self, line_id: str) -> StepBackRules:
        with self._read() as session:
            row = session.get(StepBackRulesRow, line_id)
        return StepBackRules() if row is None else _RULES.validate_python(row.settings)

    def set_rules(self, line_id: str, rules: StepBackRules, *, actor: Actor) -> None:
        failures.check_rules(rules)
        line = self._parts.projects.require_writable(line_id)
        kept = replace(rules, off_reason=None if rules.is_on else rules.off_reason)
        details = {
            key: f"{value:g}" if isinstance(value, float) else value
            for key, value in asdict(kept).items()
        }
        if kept.off_reason is not None:
            details["off_reason"] = one_line(kept.off_reason)
        with self._lock, self._session() as session:
            session.merge(
                StepBackRulesRow(
                    line_id=line_id,
                    project_id=line.project_id,
                    settings=_RULES.dump_python(kept, mode="json"),
                )
            )
            self._parts.audit.record(
                "monitoring.step_back_rules_changed",
                "model_line",
                line_id,
                details,
                category=AuditCategory.POLICY_CHANGE,
                project_id=line.project_id,
                actor=actor,
                session=session,
            )
        self.wake()

    # Showing it

    def watch(self, line: ModelLine) -> StepBackWatch:
        with self._read() as session:
            rows = session.scalars(
                select(StepBackRow)
                .where(StepBackRow.line_id == line.id)
                .order_by(StepBackRow.id.desc())
                .limit(20)
            ).all()
            found = [to_step_back(row, _steps(session, row.id)) for row in rows]
        last = self._last.get(line.id)
        problem = None if last is None else last.problem
        if last is not None and self._now() - last.at > STOPPED_AFTER:
            problem = Stop("The app has stopped looking at the live versions.", "Restart the app.")
        return StepBackWatch(
            line_id=line.id,
            line_name=line.name,
            rules=self.rules(line.id),
            looked_at=None if last is None else last.at,
            problem=None if problem is None else problem.reason,
            next_step=None if problem is None else problem.next_step,
            versions=() if last is None else last.versions,
            open=next((it for it in found if it.closed_at is None), None),
            earlier=tuple(it for it in found if it.closed_at is not None),
        )

    def get(self, step_back_id: str) -> StepBack:
        with self._read() as session:
            row = session.get(StepBackRow, step_back_id)
            if row is None:
                raise StepBackNotFoundError
            return to_step_back(row, _steps(session, row.id))

    def _open(self, line_id: str) -> StepBackRow | None:
        with self._read() as session:
            return _open_row(session, line_id)

    def _steps_of(self, line_id: str) -> list[BackStepRow]:
        """The steps of the one that is open."""
        with self._read() as session:
            row = _open_row(session, line_id)
            return [] if row is None else _steps(session, row.id)

    # Nobody can see it

    def _cannot_see(self, line_id: str, own: Sequence[_Seen], stop: Stop, now: datetime) -> None:
        """The app would not step back now, so silence would look like health."""
        last = self._last.get(line_id)
        self._last[line_id] = _LastLook(now, () if last is None else last.versions, stop)
        if not own:
            return
        since = self._not_seen_since.setdefault(line_id, now)
        if now - since < NOT_SEEN_FOR or line_id in self._told:
            return
        self._told.add(line_id)
        self._alerts.raise_alert(
            Problem(
                kind=AlertKind.FAILURES_NOT_SEEN,
                title=f"{own[0].line.name}: nobody can see whether the live version fails",
                detail=f"So the app would not step back from it. {stop.reason}",
                next_step=stop.next_step,
                line_id=line_id,
            )
        )

    def _can_see(self, line_id: str) -> None:
        self._not_seen_since.pop(line_id, None)
        self._told.discard(line_id)
        reason = "The requests can be counted again."
        self._alerts.end(line_id, [AlertKind.FAILURES_NOT_SEEN], reason)

    # Telling

    def _alert(self, line: ModelLine) -> None:
        open_ = self._open(line.id)
        if open_ is None:
            return
        told = to_step_back(open_, self._steps_of(line.id))
        last = told.steps[-1]
        parts = [last.reason, last.cause_detail, last.problem or ""]
        if told.state is not StepBackState.MOVING:
            parts.append("Nothing goes forward again until a person has looked.")
        self._alerts.raise_alert(
            Problem(
                kind=AlertKind.STEPPED_BACK,
                title=f"{line.name}: {told.summary}",
                detail=" ".join(it for it in parts if it),
                next_step="Open the model line, look at what happened, and close it with a reason.",
                findings=tuple(
                    CheckFinding(
                        key=f"step:{step.id}:{step.problem is None}",
                        title=summary_of(step),
                        detail=step.problem or step.reason,
                    )
                    for step in told.steps
                ),
                line_id=line.id,
            )
        )

    def _write_run_log(self, step: BackStepRow) -> None:
        outcome = {
            BackStepState.RUNNING: Outcome.STARTED,
            BackStepState.DONE: Outcome.SUCCEEDED,
            BackStepState.FAILED: Outcome.FAILED,
        }[BackStepState(step.state)]
        self._log_event(
            step.line_id,
            LineEvent(
                stage=Stage.MONITOR,
                summary=summary_of(to_step(step)),
                trigger=_TRIGGER,
                outcome=outcome,
                run_id=step.id,
                result_path=_page(step.line_id),
                reason=step.problem or step.reason,
                details={
                    "rule": step.rule,
                    "cause": step.cause,
                    "version_id": step.version_id,
                    "to": step.way,
                    "to_version_id": step.to_version_id,
                },
            ),
        )

    def _log_event(self, line_id: str, event: LineEvent) -> None:
        try:
            self._parts.projects.log(line_id, event)
        except Exception:  # the step itself is stored
            _log.exception("The run log of the line %s was not written", line_id)

    def _record(self, session: Session, action: str, step: BackStepRow, project_id: str) -> None:
        self._parts.audit.record(
            action,
            "model_line",
            step.line_id,
            {
                "step_back_id": step.step_back_id,
                "step_id": step.id,
                "version_id": step.version_id,
                "rule": step.rule,
                "reason": one_line(step.reason),
                "cause": step.cause,
                "to": step.way,
                "to_name": step.to_name,
                "to_version_id": step.to_version_id,
                "passed_over": None if step.passed_over is None else one_line(step.passed_over),
                "problem": None if step.problem is None else one_line(step.problem),
            },
            category=AuditCategory.DEPLOYMENT,
            result=AuditResult.FAILED
            if step.state == BackStepState.FAILED
            else AuditResult.SUCCEEDED,
            project_id=project_id,
            actor=THE_APP,
            session=session,
        )

    def _tell(self, row: StepBackRow) -> None:
        self._parts.publish(
            TOPIC_STEP_BACK,
            {"line_id": row.line_id, "step_back_id": row.id, "state": str(row.state)},
        )


def _reason_of(error: Exception, log: str, about: str) -> Stop:
    return reason_of(error, log, about, "The app tries again by itself.")


def _page(line_id: str) -> str:
    return f"/monitoring/lines/{line_id}"


def _open_row(session: Session, line_id: str) -> StepBackRow | None:
    return session.scalars(
        select(StepBackRow).where(StepBackRow.line_id == line_id, StepBackRow.closed_at.is_(None))
    ).first()


def _steps(session: Session, step_back_id: str) -> list[BackStepRow]:
    query = select(BackStepRow).where(BackStepRow.step_back_id == step_back_id)
    return list(session.scalars(query.order_by(BackStepRow.id)))


def _to_health(it: _Seen, finding: Finding | None, now: datetime) -> LiveHealth:
    held, figures = it.version.held, it.figures
    if held is not None:
        state, reason = HealthState.HELD_BACK, f"It gets no requests. {held.reason}"
    elif finding is not None:
        state, reason = HealthState.FAILS, finding.reason
    elif figures is None:
        state, reason = HealthState.TOO_FEW, "Its requests cannot be counted now."
    else:
        state, reason = failures.health(it.rules, figures)
    return LiveHealth(
        version_id=it.version.id,
        version_name=it.version.name,
        state=state,
        reason=reason,
        since=now if figures is None else figures.since,
        requests=0 if figures is None else figures.requests,
        failed=0 if figures is None else figures.failed,
        p95_seconds=None if figures is None else figures.p95_seconds,
    )


def to_step(row: BackStepRow) -> BackStep:
    return BackStep(
        id=row.id,
        version_id=row.version_id,
        version_name=row.version_name,
        rule=FailureRule(row.rule),
        reason=row.reason,
        cause=FailureCause(row.cause),
        cause_detail=row.cause_detail,
        to=StepBackTo(row.way),
        to_name=row.to_name,
        to_version_id=row.to_version_id,
        passed_over=row.passed_over,
        state=BackStepState(row.state),
        problem=row.problem,
        started_at=row.started_at,
        ended_at=row.ended_at,
    )


def to_step_back(row: StepBackRow, steps: Sequence[BackStepRow]) -> StepBack:
    shown = tuple(to_step(step) for step in steps)
    return StepBack(
        id=row.id,
        line_id=row.line_id,
        state=StepBackState(row.state),
        summary=summary_of(shown[-1]),
        steps=shown,
        opened_at=row.opened_at,
        closed_at=row.closed_at,
        closed_by=row.closed_by,
        close_reason=row.close_reason,
    )


def summary_of(step: BackStep) -> str:
    name, other = step.version_name, step.to_name
    if step.to is StepBackTo.NOTHING:
        return f"{name} fails, and nothing else can take over."
    if step.state is BackStepState.RUNNING:
        return f"{name} fails, so the app moves the traffic to {other}."
    if step.state is BackStepState.FAILED:
        return f"{name} fails, and {other} could not take over."
    if step.to is StepBackTo.NEXT_MODEL:
        return f"{name} failed and is held back. Now {other} answers."
    return f"{name} failed. Now {other} answers."

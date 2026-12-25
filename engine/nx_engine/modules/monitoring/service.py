"""What `monitoring` does: it tests the versions that answer real users at set times.

``tick`` runs every half minute. It plans what is due, starts one check at a time, follows it
to its end and says what was found. Everything it needs to go on after a restart is in the
database, so a crash loses no check and starts none twice.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import TOPIC_VERSION_CHANGED, Datasets
from nx_engine.contracts.distill import Distill
from nx_engine.contracts.evaluation import (
    Evaluation,
    EvaluationRun,
    RunNotFoundError,
    RunState,
    Subject,
)
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.monitoring import (
    DEFAULT_LIMIT,
    TOPIC_CHECK,
    TOPIC_REFRESH,
    AlertKind,
    CaseWatch,
    CheckFinding,
    CheckNotFoundError,
    CheckState,
    LineNotWatchedError,
    LineWatch,
    LiveCheck,
    Monitoring,
    NothingToCheckError,
    PartResult,
    Refresh,
    RefreshPlan,
    RefreshWatch,
    StartKind,
    StepBackWatch,
    TrafficKind,
    TrafficPoint,
    TrafficWatch,
    WatchAlert,
    WatchSchedule,
    WatchState,
)
from nx_engine.contracts.projects import (
    LineEvent,
    LineNotFoundError,
    ModelLine,
    Outcome,
    Projects,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.registry import (
    TOPIC_GATE_DECIDED,
    TOPIC_STATUS_CHANGED,
    Gates,
    Registry,
    Version,
)
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import (
    LOCAL_USER,
    THE_APP,
    Actor,
    Audit,
    AuditCategory,
    AuditResult,
    Security,
)
from nx_engine.contracts.serving import Serving
from nx_engine.contracts.sources import Sources
from nx_engine.contracts.traces import Traces
from nx_engine.contracts.training import Training
from nx_engine.core import db, events, jobs
from nx_engine.core import registry as modules
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.monitoring.alerts import FINDINGS, WORKSPACE, Alerts, Problem
from nx_engine.modules.monitoring.cases import TICK_SECONDS as CASES_TICK_SECONDS
from nx_engine.modules.monitoring.cases import CaseParts, TestCases
from nx_engine.modules.monitoring.comparisons import ANSWERS_USERS, LiveParts
from nx_engine.modules.monitoring.errors import detail_of
from nx_engine.modules.monitoring.judge import StartValue, Verdict, judge, results_of
from nx_engine.modules.monitoring.live import TICK_SECONDS as TRAFFIC_TICK_SECONDS
from nx_engine.modules.monitoring.live import LiveTraffic
from nx_engine.modules.monitoring.models import (
    AlertRow,
    BackStepRow,
    CaseLookRow,
    CaseSuggestionRow,
    CheckRow,
    ExpectedRow,
    LiveSampleRow,
    RefreshLineRow,
    RefreshNoteRow,
    RefreshRow,
    RoundRow,
    ScheduleRow,
    StartRow,
    StepBackRow,
    StepBackRulesRow,
    TrafficDayRow,
    TrafficPointRow,
    TrafficRow,
    TrafficStartRow,
)
from nx_engine.modules.monitoring.one_writer import one_writer
from nx_engine.modules.monitoring.participant import MonitorStage
from nx_engine.modules.monitoring.ports import (
    Clock,
    LiveScoring,
    LiveTraces,
    OpenSession,
    Publish,
    later,
    one_line,
)
from nx_engine.modules.monitoring.refresh import TICK_SECONDS as REFRESH_TICK_SECONDS
from nx_engine.modules.monitoring.refresh import Refreshes, RefreshParts
from nx_engine.modules.monitoring.refresh_data import DataParts
from nx_engine.modules.monitoring.removals import TICK_SECONDS as REMOVAL_TICK_SECONDS
from nx_engine.modules.monitoring.removals import RemovalParts, Removals
from nx_engine.modules.monitoring.schedule import (
    Ticker,
    WallClock,
    check_schedule,
    next_after,
    this_computer,
)
from nx_engine.modules.monitoring.stepback import TICK_SECONDS as STEP_BACK_TICK_SECONDS
from nx_engine.modules.monitoring.stepback import StepBackParts, StepBacks
from nx_engine.modules.monitoring.stored_traces import StoredTraces

_log = logging.getLogger(__name__)

TICK_SECONDS = 30.0
LATE_AFTER = timedelta(minutes=10)
"""A check that starts later than this after its time is marked as late (proposed)."""
STOPPED_AFTER = timedelta(minutes=5)
"""Without a tick for this long, the screens say that the app has stopped checking (proposed)."""
LINKS, RELEASES = "links", "releases"
_ROUNDS = {LINKS: timedelta(days=1), RELEASES: timedelta(hours=1)}
_PARTS = TypeAdapter(tuple[PartResult, ...])
_SCHEDULE = TypeAdapter(WatchSchedule)
_OPEN = (CheckState.WAITING, CheckState.RUNNING)


@dataclass(frozen=True, slots=True, kw_only=True)
class Parts:
    """The other parts of the app. Tests put in stand-ins."""

    session: OpenSession
    read_session: OpenSession
    projects: Projects
    registry: Registry
    evaluation: Evaluation
    router: Router
    serving: Serving
    gates: Gates
    training: Training
    datasets: Datasets
    curation: Curation
    sources: Sources
    cost: Cost
    compute: Compute
    catalogue: Catalogue
    llm: Llm
    traces: LiveTraces
    scoring: LiveScoring
    distill: Callable[[], Distill | None]
    """None: this version of the app has no distillation."""
    security: Security
    audit: Audit
    publish: Publish
    clock: Clock = utc_now
    who: Callable[[], Actor] = lambda: LOCAL_USER
    """Whoever is acting now."""
    as_the_app: Callable[[], AbstractContextManager[object]] = nullcontext
    wall_clock: WallClock = this_computer


class MonitoringService:
    """Implements ``Monitoring``."""

    def __init__(self, parts: Parts) -> None:
        self._parts = parts
        self._session = parts.session
        self._read = parts.read_session
        self._now = parts.clock
        self.alert_book = Alerts(
            session=parts.session,
            read_session=parts.read_session,
            audit=parts.audit,
            publish=parts.publish,
            clock=parts.clock,
        )
        self.live_traffic = LiveTraffic(
            LiveParts(
                session=parts.session,
                read_session=parts.read_session,
                projects=parts.projects,
                registry=parts.registry,
                router=parts.router,
                traces=parts.traces,
                scoring=parts.scoring,
                cost=parts.cost,
                audit=parts.audit,
                publish=parts.publish,
                clock=parts.clock,
            ),
            self.alert_book,
        )
        self.step_backs = StepBacks(
            StepBackParts(
                session=parts.session,
                read_session=parts.read_session,
                projects=parts.projects,
                registry=parts.registry,
                router=parts.router,
                serving=parts.serving,
                audit=parts.audit,
                publish=parts.publish,
                clock=parts.clock,
                as_the_app=parts.as_the_app,
                checks=self._checks_of,
                check_again=self._check_again,
            ),
            self.alert_book,
        )
        data = DataParts(
            registry=parts.registry,
            datasets=parts.datasets,
            curation=parts.curation,
            sources=parts.sources,
            evaluation=parts.evaluation,
        )
        self.test_case_book = TestCases(
            CaseParts(
                session=parts.session,
                read_session=parts.read_session,
                projects=parts.projects,
                catalogue=parts.catalogue,
                llm=parts.llm,
                data=data,
                audit=parts.audit,
                publish=parts.publish,
                clock=parts.clock,
                as_the_app=parts.as_the_app,
                left_out=lambda line_id: self.refreshes.left_out(line_id),
            )
        )
        self.refreshes = Refreshes(
            RefreshParts(
                session=parts.session,
                read_session=parts.read_session,
                projects=parts.projects,
                registry=parts.registry,
                gates=parts.gates,
                evaluation=parts.evaluation,
                training=parts.training,
                serving=parts.serving,
                compute=parts.compute,
                cost=parts.cost,
                data=data,
                audit=parts.audit,
                publish=parts.publish,
                clock=parts.clock,
                as_the_app=parts.as_the_app,
                look_at_cases=self.test_case_book.look,
                checks=self._checks_of,
                is_stepping_back=self.step_backs.is_open,
            ),
            self.alert_book,
        )
        self.removals = Removals(
            RemovalParts(
                session=parts.session,
                read_session=parts.read_session,
                projects=parts.projects,
                data=data,
                training=parts.training,
                security=parts.security,
                audit=parts.audit,
                traces=parts.traces,
                publish=parts.publish,
                clock=parts.clock,
                as_the_app=parts.as_the_app,
                refreshes=self.refreshes,
                test_cases=self.test_case_book,
                distill=parts.distill,
                llm=parts.llm,
            ),
            self.alert_book,
        )
        self._one_at_a_time = threading.Lock()
        self._last_tick = parts.clock()
        self._failed_at: dict[str, datetime] = {}
        """When a line could not be looked at. A tick comes twice a minute, an alert does not."""
        self.wake: Callable[[], None] = lambda: None
        """Set by ``start()``. It makes the next tick happen now."""

    # The clockwork

    def tick(self) -> None:
        with self._one_at_a_time:
            for line in self._lines():
                self._safely(line.id, lambda line=line: self._plan(line))  # type: ignore[misc]
            self._work()
            self._go_round()
            self._last_tick = self._now()

    @property
    def has_stopped(self) -> bool:
        """The clockwork itself does not run. Read by the screens, so that it is seen."""
        return self._now() - self._last_tick > STOPPED_AFTER

    def _lines(self) -> list[ModelLine]:
        return [
            line
            for project in self._parts.projects.list_projects()
            for line in self._parts.projects.list_lines(project.id)
        ]

    def _safely(self, line_id: str, step: Callable[[], None]) -> None:
        """One line that cannot be read holds up no other, and is not passed over in silence."""
        try:
            step()
        except Exception as error:
            failed_at = self._failed_at.get(line_id)
            if failed_at is not None and self._now() - failed_at < timedelta(hours=1):
                return
            self._failed_at[line_id] = self._now()
            _log.exception("The model line %s could not be checked", line_id)
            detail = detail_of(error) or "The app had an error. The log has more."
            self.alert_book.raise_alert(
                Problem(
                    kind=AlertKind.NOT_RUN,
                    title="The live versions could not be looked at",
                    detail=str(detail),
                    next_step=str(
                        getattr(error, "next_step", "Restart the app. The check is tried again.")
                    ),
                    line_id=line_id,
                )
            )
        else:
            self._failed_at.pop(line_id, None)
            self.alert_book.end(line_id, [AlertKind.NOT_RUN], "They can be looked at again.")

    # Planning

    def _plan(self, line: ModelLine) -> None:
        now = self._now()
        live = self._live(line.id)
        self._forget_those_that_left(line.id, live)
        with self._session() as session:
            row = session.get(ScheduleRow, line.id)
            if row is None:
                if not live:
                    return
                row = ScheduleRow(
                    line_id=line.id,
                    project_id=line.project_id,
                    settings=_SCHEDULE.dump_python(WatchSchedule(), mode="json"),
                    next_at=None,
                )
                session.add(row)
                self._record_schedule(session, row, THE_APP)
            schedule = _SCHEDULE.validate_python(row.settings)
            if not schedule.is_on or not live:
                row.next_at = None
                return
            following = next_after(schedule, now, self._parts.wall_clock)
            if row.next_at is None or row.next_at > now:
                # A clock that was wrong for a while must not leave the next check far away.
                row.next_at = following if row.next_at is None else min(row.next_at, following)
                return
            due, row.next_at = row.next_at, following
            for version in live:
                self._add_check(session, version, due_at=due, by_hand=False)

    def _live(self, line_id: str) -> list[Version]:
        return list(self._parts.registry.list_versions(line_id, statuses=ANSWERS_USERS).items)

    def _add_check(
        self, session: Session, version: Version, *, due_at: datetime, by_hand: bool
    ) -> CheckRow | None:
        waits = select(CheckRow.id).where(
            CheckRow.version_id == version.id, CheckRow.state.in_(_OPEN)
        )
        if session.scalar(waits) is not None:
            return None
        row = CheckRow(
            id=new_id(),
            line_id=version.line_id,
            version_id=version.id,
            version_name=version.name,
            state=CheckState.WAITING,
            by_hand=by_hand,
            due_at=due_at,
            is_late=False,
        )
        session.add(row)
        session.flush()
        self._tell(row)
        return row

    def _forget_those_that_left(self, line_id: str, live: Sequence[Version]) -> None:
        """An alert about a version that answers nobody any more helps nobody."""
        ids = {version.id for version in live}
        for alert in self.alert_book.list_alerts(line_id=line_id, only_open=True, limit=500):
            if alert.version_id is not None and alert.version_id not in ids:
                self.alert_book.close(
                    alert.id,
                    reason="The version does not answer real users any more.",
                    actor=THE_APP,
                )

    # Working off: one check at a time, so that two never share one graphics card

    def _work(self) -> None:
        while True:
            check = self._next_check()
            if check is None:
                return
            if check.state == CheckState.WAITING and not self._begin(check):
                continue
            if not self._follow(check.id):
                return

    def _next_check(self) -> CheckRow | None:
        """The one that runs, or else the one that has waited for the longest."""
        query = (
            select(CheckRow)
            .where(CheckRow.state.in_(_OPEN))
            .order_by(CheckRow.state == CheckState.WAITING, CheckRow.due_at, CheckRow.id)
            .limit(1)
        )
        with self._read() as session:
            return session.scalars(query).first()

    def _begin(self, check: CheckRow) -> bool:
        """Starts the test run. False when the check has ended already."""
        now = self._now()
        try:
            run = self._start_run(check)
        except Exception as error:
            run = _did_not_start(error)
        if isinstance(run, Verdict):
            self._end(check.id, run)
            return False
        with self._session() as session:
            row = session.get_one(CheckRow, check.id)
            row.state = CheckState.RUNNING
            row.started_at = now
            row.is_late = _is_late(row, now)
            row.run_id = run.id
            row.test_set_id = run.test_set_id
            row.test_set_version = run.test_set_version
            session.flush()
            self._tell(row)
        return True

    def _start_run(self, check: CheckRow) -> EvaluationRun | Verdict:
        version = self._parts.registry.get(check.version_id)
        if version.status not in ANSWERS_USERS:
            reason = f"{version.name} did not answer real users any more."
            return Verdict(state=CheckState.SKIPPED, reason=reason)
        test_set_id = self._test_set_for(version)
        if test_set_id is None:
            return Verdict(
                state=CheckState.NOT_RUN,
                reason="This model line has no test set.",
                next_step="Make a test set in Evaluation.",
            )
        # The same key gives the same run, so a crash right after this starts no second one.
        return self._parts.evaluation.run(
            test_set_id,
            Subject.version(version.id, label=version.name),
            ask_again=True,
            trigger="By hand" if check.by_hand else "The schedule of monitoring",
            idempotency_key=f"monitoring:{check.id}",
        )

    def _test_set_for(self, version: Version) -> str | None:
        with self._read() as session:
            row = session.get(ScheduleRow, version.line_id)
        chosen = None if row is None else _SCHEDULE.validate_python(row.settings).test_set_id
        if chosen is not None:
            return chosen
        of_release = self._parts.evaluation.gate(version.id).test_set_id
        if of_release is not None:
            return of_release
        test_sets = self._parts.evaluation.list_test_sets(version.line_id)
        return test_sets[0].id if test_sets else None

    def _follow(self, check_id: str) -> bool:
        """Looks at the test run. True when the check has ended."""
        with self._read() as session:
            check = session.get_one(CheckRow, check_id)
        start, kind = None, StartKind.FIRST_CHECK
        try:
            run = self._parts.evaluation.get_run(check.run_id or "")
            if not run.is_finished:
                limit = self._time_is_over(check_id)
                if limit is None:
                    return False
                self._parts.evaluation.cancel_run(run.id)
                verdict = Verdict(
                    state=CheckState.NOT_RUN,
                    reason=f"The test took longer than {limit} minutes, so it was stopped.",
                    next_step="Look at the test run for what holds it up, or set a longer limit.",
                )
            elif run.state is RunState.SUCCEEDED:
                start, kind = self._start_value(check, run)
                verdict = self._judge(run, start)
            else:
                verdict = judge(run, None, None)
        except Exception as error:
            verdict = _did_not_start(error)
        self._end(check_id, verdict, start, new_start=kind)
        return True

    def _judge(self, run: EvaluationRun, start: StartValue | None) -> Verdict:
        try:
            assessment = self._parts.evaluation.assess(run.id)
        except Exception as error:
            verdict = judge(run, None, start)
            if verdict.state is not CheckState.FINE:
                return verdict
            # Without the limits nobody knows whether this result is good enough.
            problem = _did_not_start(error)
            reason = f"The result could not be compared with the limits. {problem.reason}"
            return replace(problem, reason=reason, parts=verdict.parts)
        return judge(run, assessment, start)

    def _time_is_over(self, check_id: str) -> int | None:
        """The limit in minutes when it is reached, and None before. The time in which the
        computer slept or the app was closed does not count."""
        since = min(max(self._now() - self._last_tick, timedelta()), STOPPED_AFTER)
        with self._session() as session:
            row = session.get_one(CheckRow, check_id)
            schedule = session.get(ScheduleRow, row.line_id)
            settings = _SCHEDULE.validate_python(schedule.settings) if schedule else WatchSchedule()
            row.worked_seconds += int(since.total_seconds())
            limit = settings.time_limit_minutes
            return limit if row.worked_seconds > limit * 60 else None

    def _start_value(
        self, check: CheckRow, run: EvaluationRun
    ) -> tuple[StartValue | None, StartKind]:
        """The result to compare with. Without one, what the new one is called."""
        query = select(StartRow).where(
            StartRow.version_id == check.version_id, StartRow.test_set_id == run.test_set_id
        )
        with self._read() as session:
            rows = session.scalars(query).all()
        for row in rows:
            if row.test_set_version == run.test_set_version:
                parts = _PARTS.validate_python(row.parts)
                kind = StartKind(row.kind)
                return StartValue(kind=kind, run_id=row.run_id, parts=parts), kind
        if rows:
            return None, StartKind.NEW_TEST_SET
        release_id = self._parts.evaluation.gate(check.version_id).run_id
        if release_id is None or release_id == run.id:
            return None, StartKind.FIRST_CHECK
        try:
            release = self._parts.evaluation.get_run(release_id)
        except RunNotFoundError:  # it was deleted since then
            return None, StartKind.FIRST_CHECK
        if (release.test_set_id, release.test_set_version) != (
            run.test_set_id,
            run.test_set_version,
        ):
            return None, StartKind.NEW_TEST_SET
        parts = results_of(release)
        if release.state is not RunState.SUCCEEDED or not parts:
            return None, StartKind.FIRST_CHECK
        start = StartValue(kind=StartKind.RELEASE, run_id=release.id, parts=parts)
        with self._session() as session:
            self._keep_start(session, check, start)
        return start, StartKind.RELEASE

    def _keep_start(self, session: Session, check: CheckRow, start: StartValue) -> None:
        session.add(
            StartRow(
                id=new_id(),
                line_id=check.line_id,
                version_id=check.version_id,
                test_set_id=check.test_set_id or "",
                test_set_version=check.test_set_version or 0,
                kind=start.kind,
                run_id=start.run_id,
                parts=_PARTS.dump_python(start.parts, mode="json"),
                made_at=self._now(),
            )
        )

    def _end(
        self,
        check_id: str,
        verdict: Verdict,
        start: StartValue | None = None,
        *,
        new_start: StartKind = StartKind.FIRST_CHECK,
    ) -> None:
        """Stores the result, and raises or closes the alerts, all at once."""
        now = self._now()
        with self._session() as session:
            row = session.get_one(CheckRow, check_id)
            if row.started_at is None:
                row.started_at = now
                row.is_late = _is_late(row, now)
            is_start = start is None and verdict.state is CheckState.FINE
            if is_start:  # a bad result is nothing to measure the next ones by
                start = StartValue(kind=new_start, run_id=row.run_id or "", parts=verdict.parts)
                self._keep_start(session, row, start)
            row.state = verdict.state
            row.ended_at = now
            row.parts = _PARTS.dump_python(verdict.parts, mode="json")
            row.findings = FINDINGS.dump_python(verdict.findings, mode="json")
            row.reason, row.next_step = verdict.reason, verdict.next_step
            row.notes = list(verdict.notes)
            row.is_start = is_start
            row.start_kind = None if start is None else start.kind
            session.flush()
            check = _to_check(row)
            self._parts.audit.record(
                "monitoring.check_ended",
                "live_check",
                row.id,
                {
                    "state": check.state,
                    "version_id": check.version_id,
                    "run_id": check.run_id,
                    "is_late": check.is_late,
                    "finding_count": len(check.findings),
                    "reason": None if check.reason is None else one_line(check.reason),
                },
                category=AuditCategory.TEST,
                result=AuditResult.FAILED
                if check.state is CheckState.NOT_RUN
                else AuditResult.SUCCEEDED,
                actor=THE_APP,
                session=session,
            )
            self._alert(check)
            self._tell(row)
        self._write_run_log(check)
        if check.state is CheckState.WORSE:
            self.step_backs.wake()

    def _alert(self, check: LiveCheck) -> None:
        name = f"{self._line_name(check.line_id)}, {check.version_name}"
        if check.state is CheckState.WORSE:
            self.alert_book.raise_alert(
                Problem(
                    kind=AlertKind.WORSE,
                    title=f"{name} got worse",
                    detail=" ".join(f"{it.title}. {it.detail}" for it in check.findings),
                    next_step="Open the check, and look at the cases that fail now. "
                    "You can go back to the version before.",
                    findings=check.findings,
                    line_id=check.line_id,
                    version_id=check.version_id,
                    check_id=check.id,
                )
            )
            ran = "A later check ran."
            self.alert_book.end(check.version_id, [AlertKind.NOT_RUN], ran)
        elif check.state is CheckState.NOT_RUN:
            self.alert_book.raise_alert(
                Problem(
                    kind=AlertKind.NOT_RUN,
                    title=f"The check of {name} did not run",
                    detail=check.reason or "",
                    next_step=check.next_step or "Start the check again.",
                    line_id=check.line_id,
                    version_id=check.version_id,
                    check_id=check.id,
                )
            )
        elif check.state is CheckState.FINE:
            kinds = [AlertKind.WORSE, AlertKind.NOT_RUN]
            self.alert_book.end(check.version_id, kinds, "A later check was fine.")

    def _checks_of(self, version_id: str) -> list[LiveCheck]:
        query = (
            select(CheckRow)
            .where(CheckRow.version_id == version_id)
            .order_by(CheckRow.id.desc())
            .limit(10)
        )
        with self._read() as session:
            return [_to_check(row) for row in session.scalars(query)]

    def _check_again(self, version: Version) -> None:
        """A step back needs two bad tests in a row, so the second one starts at once."""
        with self._session() as session:
            self._add_check(session, version, due_at=self._now(), by_hand=False)
        self.wake()

    def _write_run_log(self, check: LiveCheck) -> None:
        said = {
            CheckState.FINE: "The check of {} was fine.",
            CheckState.WORSE: "{} got worse.",
            CheckState.NOT_RUN: "The check of {} did not run.",
        }.get(check.state)
        if said is None:
            return
        event = LineEvent(
            stage=Stage.MONITOR,
            summary=said.format(check.version_name),
            trigger=Trigger(kind=TriggerKind.USER, name="A check by hand")
            if check.by_hand
            else Trigger(kind=TriggerKind.SCHEDULE, name="The schedule of monitoring"),
            outcome=Outcome.FAILED if check.state is CheckState.NOT_RUN else Outcome.SUCCEEDED,
            run_id=check.id,
            result_path=f"/monitoring/lines/{check.line_id}",
            reason=check.reason,
        )
        try:
            self._parts.projects.log(check.line_id, event)
        except Exception:  # the check itself is stored
            _log.exception("The run log of the line %s was not written", check.line_id)

    # Rounds through the whole workspace

    def _go_round(self) -> None:
        now = self._now()
        for name, step in ((LINKS, self._check_links), (RELEASES, self._check_releases)):
            with self._read() as session:
                row = session.get(RoundRow, name)
            if row is not None and now < row.next_at <= now + _ROUNDS[name]:
                continue
            step()
            with self._session() as session:
                session.merge(RoundRow(name=name, next_at=now + _ROUNDS[name], last_at=now))

    def _check_links(self) -> None:
        """The trace from versions to documents, once a day (#158)."""
        title = "The trace from versions to documents has holes"
        step = "Open the trace of the version that is named, and look for what was deleted."
        try:
            errors = self._parts.registry.check_links().errors
        except Exception:
            _log.exception("The check of the links did not run")
            title = "The check of the trace did not run"
            step = "Start it again on the page of the trace. The log of the engine has more."
            detail = "The app had an error."
            findings: tuple[CheckFinding, ...] = (
                CheckFinding(key="links:error", title=title, detail=detail),
            )
        else:
            findings = tuple(
                CheckFinding(key=f"links:{it.kind.value}:{it.id}", title=it.reason, detail="")
                for it in errors[:20]
            )
            if not errors:
                self.alert_book.end(WORKSPACE, [AlertKind.BROKEN_LINKS], "All links are complete.")
                return
            title = f"{title}: {len(errors)}"
        self.alert_book.raise_alert(
            Problem(
                kind=AlertKind.BROKEN_LINKS,
                title=title,
                detail=" ".join(it.title for it in findings[:3]),
                next_step=step,
                findings=findings,
            )
        )

    def look_at_releases(self, changes: Sequence[events.Event] = ()) -> None:
        """Somebody may not see a document any more. A live model may have learned from it."""
        if not any(it.data.get("action") == "audience_narrowed" for it in changes):
            return
        with self._session() as session:
            if (row := session.get(RoundRow, RELEASES)) is not None:
                row.next_at = self._now()
        self.wake()

    def _check_releases(self) -> None:
        """A release that ended, for example an override, does not stop a running version."""
        for line in self._lines():
            self._safely(line.id, lambda line=line: self._check_release(line))  # type: ignore[misc]

    def _check_release(self, line: ModelLine) -> None:
        for version in self._live(line.id):
            answer = self._parts.registry.can_serve(version.id)
            title = f"{line.name}, {version.name} answers real users, but it may not"
            if answer.allowed and version.held is None:
                # A person decides about this one, so the version stays in service (DAT-12).
                answer = self._parts.registry.check_audience(version.id)
                title = f"{line.name}, {version.name} answers people who may not see its documents"
            if answer.allowed or version.held is not None:
                reason = "It may answer real users again."
                if version.held is not None:
                    reason = "It is held back, so it answers nobody."
                self.alert_book.end(version.id, [AlertKind.MAY_NOT_SERVE], reason)
                continue
            self.alert_book.raise_alert(
                Problem(
                    kind=AlertKind.MAY_NOT_SERVE,
                    title=title,
                    detail=" ".join(answer.reasons),
                    next_step=answer.next_step or "Open the version, and decide about it.",
                    line_id=line.id,
                    version_id=version.id,
                )
            )

    # The contract

    def watch(self, line_id: str) -> LineWatch:
        return self._watch(self.line(line_id))

    def line(self, line_id: str) -> ModelLine:
        try:
            return self._parts.projects.get_line(line_id)
        except LineNotFoundError as error:
            raise LineNotWatchedError from error

    def list_watches(self, project_id: str | None = None) -> list[LineWatch]:
        """Every model line, and also those that nobody watches. They say why."""
        lines = self._lines() if project_id is None else self._lines_of(project_id)
        return [self._watch(line) for line in lines]

    def _lines_of(self, project_id: str) -> list[ModelLine]:
        return list(self._parts.projects.list_lines(project_id))

    def _watch(self, line: ModelLine) -> LineWatch:
        live = self._live(line.id)
        with self._read() as session:
            row = session.get(ScheduleRow, line.id)
            running = session.scalars(
                select(CheckRow)
                .where(CheckRow.line_id == line.id, CheckRow.state.in_(_OPEN))
                .order_by(CheckRow.state == CheckState.WAITING, CheckRow.id)
            ).first()
            last = [
                session.scalars(
                    select(CheckRow)
                    .where(
                        CheckRow.version_id == version.id,
                        CheckRow.state.not_in((*_OPEN, CheckState.SKIPPED)),
                    )
                    .order_by(CheckRow.id.desc())
                    .limit(1)
                ).first()
                for version in live
            ]
        ended = [None if it is None else _to_check(it) for it in last]
        schedule = WatchSchedule() if row is None else _SCHEDULE.validate_python(row.settings)
        next_at = None if row is None else row.next_at
        if live and schedule.is_on and next_at is None:  # the next tick stores it
            next_at = next_after(schedule, self._now(), self._parts.wall_clock)
        alerts = self.alert_book.list_alerts(line_id=line.id, only_open=True, limit=DEFAULT_LIMIT)
        state, reason = self._state(live, schedule, next_at, ended, alerts)
        done = [it for it in ended if it is not None]
        return LineWatch(
            line_id=line.id,
            line_name=line.name,
            project_id=line.project_id,
            state=state,
            reason=reason,
            schedule=schedule,
            next_check_at=next_at if live and schedule.is_on else None,
            live_versions=tuple(version.name for version in live),
            running=None if running is None else _to_check(running),
            last=max(done, key=lambda it: it.id, default=None),
            alerts=tuple(alerts),
        )

    def _state(
        self,
        live: Sequence[Version],
        schedule: WatchSchedule,
        next_at: datetime | None,
        ended: Sequence[LiveCheck | None],
        alerts: Sequence[WatchAlert],
    ) -> tuple[WatchState, str]:
        """Only a check that ran, in time, for each live version makes a line "fine"."""
        if not live:
            return WatchState.NO_LIVE_VERSION, "No version answers real users."
        if alerts:
            return WatchState.NEEDS_ATTENTION, alerts[0].title + "."
        if not schedule.is_on:
            return WatchState.OFF, f"Somebody turned the checks off: {schedule.off_reason}"
        for version in live:
            if version.held is not None:
                return (
                    WatchState.NEEDS_ATTENTION,
                    f"{version.name} is held back: {version.held.reason}",
                )
        now = self._now()
        if self.has_stopped:
            return WatchState.OVERDUE, "The app has stopped checking. Restart it."
        if next_at is not None and now - next_at > LATE_AFTER:
            return WatchState.OVERDUE, "The check should have started by now."
        for version, check in zip(live, ended, strict=True):
            if check is None:
                return (
                    WatchState.NOT_CHECKED_YET,
                    f"{version.name} was not checked since it is live.",
                )
            if check.state is not CheckState.FINE:
                found = "got worse" if check.state is CheckState.WORSE else "was not checked"
                return (
                    WatchState.NEEDS_ATTENTION,
                    f"{version.name} {found} at the last time, and somebody closed the alert.",
                )
        return WatchState.FINE, "The last check of each live version was fine."

    def alerts(
        self, *, line_id: str | None = None, only_open: bool = True, limit: int = DEFAULT_LIMIT
    ) -> Sequence[WatchAlert]:
        return self.alert_book.list_alerts(line_id=line_id, only_open=only_open, limit=limit)

    def checks(self, line_id: str, *, limit: int = DEFAULT_LIMIT) -> Sequence[LiveCheck]:
        query = (
            select(CheckRow)
            .where(CheckRow.line_id == line_id)
            .order_by(CheckRow.id.desc())
            .limit(limit)
        )
        with self._read() as session:
            return [_to_check(row) for row in session.scalars(query)]

    def get_check(self, check_id: str) -> LiveCheck:
        with self._read() as session:
            row = session.get(CheckRow, check_id)
        if row is None:
            raise CheckNotFoundError
        return _to_check(row)

    def check_now(self, line_id: str) -> Sequence[LiveCheck]:
        self.watch(line_id)
        live = self._live(line_id)
        if not live:
            raise NothingToCheckError
        with self._session() as session:
            for version in live:
                self._add_check(session, version, due_at=self._now(), by_hand=True)
            self._parts.audit.record(
                "monitoring.check_requested",
                "model_line",
                line_id,
                {"versions": ", ".join(version.name for version in live)},
                category=AuditCategory.TEST,
                session=session,
            )
            rows = session.scalars(
                select(CheckRow).where(CheckRow.line_id == line_id, CheckRow.state.in_(_OPEN))
            )
            found = [_to_check(row) for row in rows]
        self.wake()
        return found

    def set_schedule(
        self, line_id: str, schedule: WatchSchedule, *, actor: Actor = LOCAL_USER
    ) -> LineWatch:
        check_schedule(schedule)
        line = self._parts.projects.require_writable(line_id)
        if schedule.test_set_id is not None:
            self._parts.evaluation.get_test_set(schedule.test_set_id)
        kept = replace(schedule, off_reason=None if schedule.is_on else schedule.off_reason)
        has_live = bool(self._live(line_id))
        with self._session() as session:
            row = session.get(ScheduleRow, line_id)
            if row is None:
                row = ScheduleRow(line_id=line_id, project_id=line.project_id, next_at=None)
                session.add(row)
            row.settings = _SCHEDULE.dump_python(kept, mode="json")
            row.next_at = (
                next_after(kept, self._now(), self._parts.wall_clock)
                if kept.is_on and has_live
                else None
            )
            self._record_schedule(session, row, actor)
        return self.watch(line_id)

    def traffic(self, line_id: str) -> TrafficWatch:
        return self.live_traffic.watch(self.line(line_id))

    def points(
        self,
        line_id: str,
        kind: TrafficKind,
        *,
        version_id: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Sequence[TrafficPoint]:
        self.line(line_id)
        return self.live_traffic.points(line_id, kind, version_id=version_id, limit=limit)

    def step_back(self, line_id: str) -> StepBackWatch:
        return self.step_backs.watch(self.line(line_id))

    def test_cases(self, line_id: str) -> CaseWatch:
        return self.test_case_book.watch(self.line(line_id).id)

    def refresh(self, line_id: str) -> RefreshWatch:
        return self.refreshes.watch(self.line(line_id))

    def plan_refresh(
        self,
        line_id: str,
        *,
        from_the_start: bool = False,
        without_documents: Collection[str] = (),
    ) -> RefreshPlan:
        return self.refreshes.plan(
            self.line(line_id),
            from_the_start=from_the_start,
            without_documents=without_documents,
        )

    def start_refresh(
        self,
        line_id: str,
        *,
        reason: str = "",
        from_the_start: bool = False,
        without_documents: Collection[str] = (),
        actor: Actor | None = None,
    ) -> Refresh:
        self.line(line_id)
        return self.refreshes.start(
            line_id,
            reason=reason,
            from_the_start=from_the_start,
            without_documents=without_documents,
            actor=actor or self._parts.who(),
        )

    def close_alert(self, alert_id: str, *, reason: str, actor: Actor) -> WatchAlert:
        """The one about a step back is closed together with it, because closing it says the
        same: a person has looked."""
        alert = self.alert_book.get(alert_id)
        if alert.kind is AlertKind.STEPPED_BACK and alert.is_open and alert.line_id is not None:
            self.step_backs.close_by_alert(alert.line_id, reason=reason, actor=actor)
        return self.alert_book.close(alert_id, reason=reason, actor=actor)

    # What `projects` asks before it deletes a line

    def count_for(self, line_id: str) -> dict[str, int]:
        with self._read() as session:
            return {
                name: session.scalar(
                    select(func.count()).select_from(table).where(table.line_id == line_id)
                )
                or 0
                for name, table in (
                    ("checks", CheckRow),
                    ("alerts", AlertRow),
                    ("days of live traffic", TrafficDayRow),
                    ("scored live answers", LiveSampleRow),
                    ("steps back", StepBackRow),
                    ("refreshes", RefreshRow),
                    ("suggestions for test cases", CaseSuggestionRow),
                )
            }

    def delete_line(self, line_id: str) -> None:
        with self._session() as session:
            for table in _OF_A_LINE:
                session.execute(delete(table).where(table.line_id == line_id))
            self.removals.forget_line(session, line_id)
            self._parts.audit.record(
                "monitoring.line_deleted", "model_line", line_id, {}, actor=THE_APP, session=session
            )

    # Small pieces

    def _line_name(self, line_id: str) -> str:
        try:
            return self._parts.projects.get_line(line_id).name
        except Exception:  # only a name
            return line_id

    def _record_schedule(self, session: Session, row: ScheduleRow, actor: Actor) -> None:
        schedule = _SCHEDULE.validate_python(row.settings)
        details: dict[str, Any] = asdict(schedule)
        details["every"] = schedule.every.value
        if schedule.off_reason is not None:
            details["off_reason"] = one_line(schedule.off_reason)
        self._parts.audit.record(
            "monitoring.schedule_changed",
            "model_line",
            row.line_id,
            details,
            category=AuditCategory.POLICY_CHANGE,
            project_id=row.project_id,
            actor=actor,
            session=session,
        )

    def _tell(self, row: CheckRow) -> None:
        self._parts.publish(
            TOPIC_CHECK,
            {
                "check_id": row.id,
                "line_id": row.line_id,
                "version_id": row.version_id,
                "state": str(row.state),
            },
        )


def _is_late(row: CheckRow, now: datetime) -> bool:
    return not row.by_hand and now - row.due_at > LATE_AFTER


def _did_not_start(error: Exception) -> Verdict:
    detail = detail_of(error)
    if detail is None:
        _log.exception("A check of a live version did not run", exc_info=error)
    return Verdict(
        state=CheckState.NOT_RUN,
        reason=str(detail or "The app had an error. The log of the engine has more."),
        next_step=str(getattr(error, "next_step", "Start the check again.")),
    )


def _to_check(row: CheckRow) -> LiveCheck:
    return LiveCheck(
        id=row.id,
        line_id=row.line_id,
        version_id=row.version_id,
        version_name=row.version_name,
        state=CheckState(row.state),
        by_hand=row.by_hand,
        due_at=row.due_at,
        is_late=row.is_late,
        started_at=row.started_at,
        ended_at=row.ended_at,
        run_id=row.run_id,
        test_set_id=row.test_set_id,
        test_set_version=row.test_set_version,
        parts=_PARTS.validate_python(row.parts),
        findings=FINDINGS.validate_python(row.findings),
        reason=row.reason,
        next_step=row.next_step,
        start_kind=None if row.start_kind is None else StartKind(row.start_kind),
        is_start=row.is_start,
        notes=tuple(row.notes),
    )


_OF_A_LINE = (
    CheckRow,
    AlertRow,
    StartRow,
    ScheduleRow,
    TrafficRow,
    TrafficDayRow,
    LiveSampleRow,
    TrafficStartRow,
    TrafficPointRow,
    ExpectedRow,
    BackStepRow,
    StepBackRow,
    StepBackRulesRow,
    RefreshNoteRow,
    RefreshRow,
    RefreshLineRow,
    CaseSuggestionRow,
    CaseLookRow,
)


# The one service of the open workspace

_service: MonitoringService | None = None
_tickers: tuple[Ticker, ...] = ()
_stop_listening: tuple[Callable[[], None], ...] = ()


def create() -> Monitoring:
    """Return the implementation of this module's contract. The registry calls this once."""
    return the_service()


def the_service() -> MonitoringService:
    global _service
    if _service is None:
        _service = _make()
    return _service


def start() -> None:
    """The start of the engine calls this. What was missed while it was closed is due now."""
    global _service, _tickers, _stop_listening
    _service = _make()
    checks = Ticker(_service.tick, TICK_SECONDS)
    # Of its own, because the scores of a day can take many minutes.
    traffic = Ticker(_service.live_traffic.tick, TRAFFIC_TICK_SECONDS)
    # Of its own as well, because a version that fails cannot wait for a test to end.
    steps = Ticker(_service.step_backs.tick, STEP_BACK_TICK_SECONDS)
    # Reading the rows of a large dataset holds up neither of them.
    refreshes = Ticker(_service.refreshes.tick, REFRESH_TICK_SECONDS)
    # And a model that writes drafts for test cases takes its time.
    cases = Ticker(_service.test_case_book.tick, CASES_TICK_SECONDS)
    # And the search for a name reads every document of a project.
    removals = Ticker(_service.removals.tick, REMOVAL_TICK_SECONDS)
    _tickers = (checks, traffic, steps, refreshes, cases, removals)
    _service.wake, _service.live_traffic.wake = checks.wake, traffic.wake
    _service.step_backs.wake = steps.wake
    _service.refreshes.wake = refreshes.wake
    _service.test_case_book.wake = cases.wake
    _service.removals.wake = removals.wake
    look_again = _service.refreshes.look_again
    _stop_listening = (
        events.subscribe(TOPIC_GATE_DECIDED, look_again),
        events.subscribe(TOPIC_VERSION_CHANGED, look_again),
        events.subscribe(TOPIC_VERSION_CHANGED, _service.look_at_releases),
        events.subscribe(TOPIC_STATUS_CHANGED, _service.removals.look_again),
        events.subscribe(TOPIC_REFRESH, _service.removals.look_again),
    )
    modules.get(Projects).register(MonitorStage(_service))
    for ticker in _tickers:
        ticker.start()


def stop() -> None:
    global _service, _tickers, _stop_listening
    for stop_one in _stop_listening:
        stop_one()
    _stop_listening = ()
    if _service is not None:
        _service.live_traffic.close()
    for ticker in _tickers:
        ticker.close()
    _service, _tickers = None, ()


def _make() -> MonitoringService:
    return MonitoringService(
        Parts(
            session=one_writer(db.session),
            read_session=db.read_session,
            projects=later(lambda: modules.get(Projects)),
            registry=later(lambda: modules.get(Registry)),
            evaluation=later(lambda: modules.get(Evaluation)),
            router=later(lambda: modules.get(Router)),
            serving=later(lambda: modules.get(Serving)),
            gates=later(lambda: modules.get(Gates)),
            training=later(lambda: modules.get(Training)),
            datasets=later(lambda: modules.get(Datasets)),
            curation=later(lambda: modules.get(Curation)),
            sources=later(lambda: modules.get(Sources)),
            cost=later(lambda: modules.get(Cost)),
            compute=later(lambda: modules.get(Compute)),
            catalogue=later(lambda: modules.get(Catalogue)),
            llm=later(lambda: modules.get(Llm)),
            traces=StoredTraces(lambda: modules.get(Traces)),
            scoring=later(lambda: modules.get(Evaluation)),
            distill=_distill,
            security=later(lambda: modules.get(Security)),
            audit=later(lambda: modules.get(Security).audit),
            publish=_publish,
            who=lambda: modules.get(Security).identity.current(),
            as_the_app=lambda: jobs.as_caller(None),
        )
    )


def _distill() -> Distill | None:
    if modules.current().source("distill") == "unavailable":
        return None
    return modules.get(Distill)


def _publish(topic: str, data: Mapping[str, object]) -> None:
    events.publish(topic, dict(data))

"""A real ``MonitoringService`` on a real SQLite file, with a clock that a test moves by hand."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nx_engine.contracts.evaluation import (
    Assessment,
    EvaluationRun,
    GateStatus,
    Rule,
    RuleResult,
    RuleStatus,
    RunState,
    SliceResult,
    Subject,
)
from nx_engine.contracts.monitoring import (
    AlertKind,
    LineWatch,
    LiveCheck,
    LiveSampleSettings,
    TrafficKind,
    TrafficPoint,
    WatchAlert,
    WatchSchedule,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.registry import Version, VersionStatus
from nx_engine.contracts.security import LOCAL_USER
from nx_engine.core.db import Database
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.distill import FakeDistill
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, FakeEvaluation, make_score
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID, FakeProjects
from nx_engine.fakes.registry import (
    LIVE_VERSION_ID,
    ROLLBACK_VERSION_ID,
    FakeGates,
    FakeRegistry,
    sample_new_version,
)
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.monitoring.alerts import Alerts, Problem
from nx_engine.modules.monitoring.models import Base
from nx_engine.modules.monitoring.ports import later
from nx_engine.modules.monitoring.schedule import WallClock
from nx_engine.modules.monitoring.service import MonitoringService, Parts

from .crowd import Crowd, Judge, LoggedRouter, StoredRequests, Street
from .library import Library
from .road import PlayedServing
from .school import School

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
FLOOR = 0.8


class FakeClock:
    def __init__(self, now: datetime = NOON) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def go(self, **time: float) -> datetime:
        self.now += timedelta(**time)
        return self.now


@dataclass(frozen=True, slots=True)
class Part:
    """The made-up result of one part of the test set."""

    name: str
    passed: int
    cases: int = 100
    errors: int = 0


GOOD = (Part("Motor", 90), Part("Travel", 90))


class Exam(FakeEvaluation):
    """A stand-in whose results have as many parts as a test wants. Its limit is 80% for each
    part, and it says "failed" when fewer are right."""

    def __init__(self) -> None:
        super().__init__(finish_at_once=False)
        self.results: dict[str, tuple[Part, ...]] = {}
        self.more_rules: tuple[RuleResult, ...] = ()
        self.broken: Exception | None = None
        self.no_limits: Exception | None = None
        self.started: list[EvaluationRun] = []

    def run(
        self,
        test_set_id: str,
        subject: Subject,
        *,
        test_set_version: int | None = None,
        include_blind: bool = False,
        ask_again: bool = False,
        trigger: str = "",
        idempotency_key: str | None = None,
    ) -> EvaluationRun:
        if self.broken is not None:
            raise self.broken
        if trigger != "A refresh":
            assert not include_blind, "a check at a set time never uses the blind cases"
            assert ask_again, "stored answers of an earlier test would hide that it got worse"
        known = set(self.runs)
        run = super().run(
            test_set_id,
            subject,
            test_set_version=test_set_version,
            include_blind=include_blind,
            ask_again=ask_again,
            trigger=trigger,
            idempotency_key=idempotency_key,
        )
        if run.id not in known:
            self.started.append(run)
        return run

    def _finished(self, run: EvaluationRun) -> EvaluationRun:
        parts = self.results.get(run.subject.version_id or "", GOOD)
        cases = sum(it.cases for it in parts)
        whole = make_score(
            sum(it.passed for it in parts), cases, errors=sum(it.errors for it in parts)
        )
        return replace(
            super()._finished(run),
            cases_done=cases,
            cases_total=cases,
            score=whole,
            slices=tuple(
                SliceResult(
                    name=it.name,
                    score=make_score(it.passed, it.cases, errors=it.errors),
                    enough_cases=it.cases >= 30,
                )
                for it in parts
            ),
        )

    def assess(self, run_id: str) -> Assessment:
        if self.no_limits is not None:
            raise self.no_limits
        run = self.get_run(run_id)
        assert run.state is RunState.SUCCEEDED
        rules = (*(_floor(it) for it in run.slices), *self.more_rules)
        ok = all(rule.is_ok for rule in rules)
        return Assessment(
            run_id=run_id,
            status=GateStatus.PASSED if ok else GateStatus.NOT_PASSED,
            summary="Made up.",
            rules=rules,
            policy_version=1,
        )

    @property
    def open_runs(self) -> list[EvaluationRun]:
        return [run for run in self.runs.values() if not run.is_finished]

    def finish_all(self) -> None:
        for run in self.open_runs:
            self.finish(run.id)


def _floor(part: SliceResult) -> RuleResult:
    rate = part.score.rate or 0.0
    return RuleResult(
        rule=Rule.SLICE_FLOOR,
        status=RuleStatus.PASSED if rate >= FLOOR else RuleStatus.FAILED,
        title=f"“{part.name}” passes at least 80%",
        detail=f"{part.score.passed} of {part.score.cases} cases passed.",
        value=rate,
        limit=FLOOR,
        unit="rate",
        distance=rate - FLOOR,
        slice=part.name,
    )


class World:
    """Everything around the service, so that a test can look at it or break it."""

    def __init__(self, path: Path) -> None:
        self.database = Database(path)
        with self.database.engine.connect().execution_options(nx_write=True) as connection:
            Base.metadata.create_all(connection)
            connection.commit()
        self.clock = FakeClock()
        self.projects = FakeProjects()
        self.registry = FakeRegistry()
        self.evaluation = Exam()
        self.security = FakeSecurity()
        self.router = LoggedRouter(self.registry)
        self.serving = PlayedServing(self.registry, self.clock)
        self.stored = StoredRequests()
        self.cost = FakeCost(now=self.clock)
        self.compute = FakeCompute()
        self.catalogue = FakeCatalogue()
        self.llm = FakeLlm(self.catalogue)
        self.judge = Judge(self.cost, self.clock)
        self.library = Library(self.registry)
        self.school = School(self.registry, self.clock)
        self.gates = FakeGates(on=True, clock=self.clock)
        self.street = Street(self.router, self.stored, self.judge)
        self.events: list[tuple[str, dict[str, object]]] = []
        self.distill = FakeDistill()
        self.service = self.new_service()

    def new_service(
        self, wall_clock: WallClock = lambda moment: _in_utc(moment)
    ) -> MonitoringService:
        """As after a new start of the app."""
        self.service = MonitoringService(
            Parts(
                session=self.database.session,
                read_session=self.database.read_session,
                projects=self.projects,
                registry=self.registry,
                evaluation=self.evaluation,
                router=self.router,
                serving=self.serving,
                gates=self.gates,
                training=self.school,
                datasets=self.library.datasets,
                curation=later(lambda: self.library.curation),
                sources=self.library.sources,
                cost=self.cost,
                compute=self.compute,
                catalogue=self.catalogue,
                llm=self.llm,
                traces=self.stored,
                scoring=self.judge,
                distill=lambda: self.distill,
                security=self.security,
                audit=self.security.audit,
                publish=self.publish,
                clock=self.clock,
                wall_clock=wall_clock,
            )
        )
        return self.service

    def publish(self, topic: str, data: Mapping[str, object]) -> None:
        self.events.append((topic, dict(data)))

    # What a test does

    def tick(self) -> None:
        self.service.tick()

    def run_for(self, minutes: int) -> None:
        """The app is open, and its clockwork goes round."""
        for _ in range(minutes):
            self.clock.go(minutes=1)
            self.tick()

    def check(self, *parts: Part, version_id: str = LIVE_VERSION_ID) -> LiveCheck:
        """One whole check with this result."""
        if parts:
            self.evaluation.results[version_id] = parts
        line_id = self.registry.get(version_id).line_id
        self.service.check_now(line_id)
        self.tick()
        self.evaluation.finish_all()
        self.tick()
        return self.service.checks(line_id)[0]

    def released_with(self, *parts: Part, version_id: str = LIVE_VERSION_ID) -> EvaluationRun:
        """The result that the release was decided with."""
        self.evaluation.results[version_id] = parts
        run = FakeEvaluation.run(self.evaluation, CLAIMS_TEST_SET_ID, Subject.version(version_id))
        run = self.evaluation.finish(run.id)
        gate = self.evaluation.set_gate(version_id, GateStatus.PASSED)
        self.evaluation.gates[version_id] = replace(
            gate,
            run_id=run.id,
            test_set_id=run.test_set_id,
            test_set_version=run.test_set_version,
        )
        return run

    def change_test_set(self) -> None:
        test_set = self.evaluation.test_sets[CLAIMS_TEST_SET_ID]
        self.evaluation.test_sets[CLAIMS_TEST_SET_ID] = replace(
            test_set, version=test_set.version + 1
        )

    def second_line(self) -> Version:
        """Another model line with a live version and a test set of its own."""
        version = self.registry.register(sample_new_version("other-run", FRAUD_LINE_ID))
        self.registry.allow(version.id)
        claims = self.evaluation.test_sets[CLAIMS_TEST_SET_ID]
        other = replace(claims, id="fraud-test-set", line_id=FRAUD_LINE_ID, name="Fraud cases")
        self.evaluation.test_sets[other.id] = other
        self.registry.set_status(version.id, VersionStatus.LIVE, reason="It is better.")
        return version

    def go_back(self) -> None:
        self.registry.set_status(
            ROLLBACK_VERSION_ID, VersionStatus.LIVE, reason="Go back.", replaces=LIVE_VERSION_ID
        )

    # Live traffic

    def live_days(self, days: int, crowd: Crowd | None = None) -> None:
        """So many days pass with this traffic, and the app looks at each one."""
        for _ in range(days):
            today = self.clock.now.replace(hour=0, minute=0, second=0, microsecond=0)
            if crowd is not None:
                self.street.day(today, crowd)
            self.clock.now = today + timedelta(days=1, hours=2)
            self.look()

    def look(self) -> None:
        self.service.live_traffic.tick()

    def score_live_answers(
        self, budget: str | None = "100", settings: LiveSampleSettings | None = None
    ) -> None:
        self.service.live_traffic.set_sample(
            CLAIMS_LINE_ID,
            settings or LiveSampleSettings(is_on=True, rate=1.0),
            None if budget is None else Money.from_decimal(budget, "USD"),
            actor=LOCAL_USER,
        )

    def point(
        self, kind: TrafficKind = TrafficKind.INPUTS, version_id: str | None = None
    ) -> TrafficPoint:
        return self.service.points(CLAIMS_LINE_ID, kind, version_id=version_id)[0]

    def every(self, schedule: WatchSchedule, line_id: str = CLAIMS_LINE_ID) -> LineWatch:
        return self.service.set_schedule(line_id, schedule)

    def watch(self, line_id: str = CLAIMS_LINE_ID) -> LineWatch:
        return self.service.watch(line_id)

    def checks(self, line_id: str = CLAIMS_LINE_ID) -> Sequence[LiveCheck]:
        return self.service.checks(line_id)

    def alerts(self, *kinds: AlertKind) -> list[WatchAlert]:
        return [it for it in self.service.alerts() if not kinds or it.kind in kinds]


def _in_utc(moment: datetime) -> datetime:
    """A computer in UTC. A moment without a zone is in the zone of the computer."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def lose_first_alert(book: Alerts, kind: AlertKind) -> list[str]:
    """The app stops once, right when it wants to tell people about this. What it says is in the
    list from then on."""
    lost: list[str] = []
    really = book.raise_alert

    def raise_alert(problem: Problem) -> WatchAlert:
        if problem.kind is kind and not lost:
            lost.append(problem.detail)
            raise OSError("Sample: the app was stopped")
        return really(problem)

    book.raise_alert = raise_alert  # type: ignore[method-assign]
    return lost

"""Stand-in for `monitoring`. Everything it returns is made up.

One model line has a live version whose last check was fine, and live traffic without a change. A
test can change `watches`, `traffics` and `kept_points`, or call
`fake.raise_sample(AlertKind.WORSE)`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from nx_engine.contracts.monitoring import (
    DEFAULT_LIMIT,
    AlertKind,
    CheckFinding,
    CheckState,
    HealthState,
    InputKind,
    InputMove,
    LineNotWatchedError,
    LineWatch,
    LiveCheck,
    LiveHealth,
    LiveSampleSettings,
    NothingToCheckError,
    PartResult,
    PointState,
    StartKind,
    StepBackRules,
    StepBackWatch,
    TrafficKind,
    TrafficPoint,
    TrafficStart,
    TrafficWatch,
    Trend,
    WatchAlert,
    WatchSchedule,
    WatchState,
)
from nx_engine.contracts.pricing import Money
from nx_engine.core.ids import new_id
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, FRAUD_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID

_NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SAMPLE_CHECK_ID = "01900000-0000-7000-8018-000000000001"

_CHECK = LiveCheck(
    id=SAMPLE_CHECK_ID,
    line_id=CLAIMS_LINE_ID,
    version_id=LIVE_VERSION_ID,
    version_name="v3",
    state=CheckState.FINE,
    by_hand=False,
    due_at=_NOW - timedelta(hours=7),
    is_late=False,
    started_at=_NOW - timedelta(hours=7),
    ended_at=_NOW - timedelta(hours=6, minutes=50),
    parts=(
        PartResult(
            name=None,
            cases=300,
            passed=264,
            errors=0,
            rate=0.88,
            low=0.838,
            high=0.915,
            start_rate=0.89,
            change=-0.01,
            change_low=-0.062,
            change_high=0.041,
            trend=Trend.NO_CLEAR_CHANGE,
        ),
    ),
    start_kind=StartKind.RELEASE,
    notes=("Sample data: these results are made up.",),
)

_TODAY = _NOW.replace(hour=0)

_INPUTS = TrafficPoint(
    kind=TrafficKind.INPUTS,
    since=_TODAY - timedelta(days=7),
    until=_TODAY,
    size=1160,
    questions=1010,
    state=PointState.NO_CLEAR_CHANGE,
    reason="Sample: people ask the same as at the start (1160 requests in 7 days).",
)
_QUALITY = TrafficPoint(
    kind=TrafficKind.QUALITY,
    version_id=LIVE_VERSION_ID,
    version_name="v3",
    since=_TODAY - timedelta(days=7),
    until=_TODAY,
    size=280,
    good=238,
    rate=0.85,
    low=0.804,
    high=0.887,
    start_rate=0.86,
    not_scored=3,
    state=PointState.NO_CLEAR_CHANGE,
    reason="Sample: 85% of 280 answers are as good as those of the reference. "
    "At the start it was 86%.",
)


def _no_traffic(line_id: str, line_name: str) -> TrafficWatch:
    return TrafficWatch(
        line_id=line_id,
        line_name=line_name,
        inputs=None,
        inputs_start=None,
        words_problem=None,
        quality=(),
        quality_start=None,
        sample=LiveSampleSettings(),
        scoring_problem="Sample: no budget is set for it.",
        scoring_next_step="Set a monthly budget for the live sample.",
        waiting=0,
        budget=None,
        spent=None,
        expected=(),
    )


_TRAFFIC = replace(
    _no_traffic(CLAIMS_LINE_ID, "Sample: Claims triage"),
    inputs=_INPUTS,
    inputs_start=TrafficStart(
        kind=TrafficKind.INPUTS,
        since=_TODAY - timedelta(days=30),
        until=_TODAY - timedelta(days=23),
        size=1180,
        reason="Sample: the first requests of the live model.",
    ),
    quality=(_QUALITY,),
    quality_start=TrafficStart(
        kind=TrafficKind.QUALITY,
        since=_TODAY - timedelta(days=30),
        until=_TODAY - timedelta(days=23),
        size=280,
        reason="Sample: the first scored answers.",
        version_name="v3",
        rate=0.86,
        reference_name="Sample: Reference A",
        judge_name="Sample: Judge",
    ),
    sample=LiveSampleSettings(is_on=True),
    scoring_problem=None,
    scoring_next_step=None,
    budget=Money.from_decimal("50", "USD"),
    spent=Money.from_decimal("11.20", "USD"),
)


_HEALTH = LiveHealth(
    version_id=LIVE_VERSION_ID,
    version_name="v3",
    state=HealthState.WORKS,
    reason="Sample: 118 of 120 requests in the last 10 minutes got an answer from it.",
    since=_NOW - timedelta(minutes=10),
    requests=120,
    failed=2,
    p95_seconds=1.4,
)


def _no_step_back(line_id: str, line_name: str) -> StepBackWatch:
    return StepBackWatch(
        line_id=line_id,
        line_name=line_name,
        rules=StepBackRules(),
        looked_at=_NOW,
        problem=None,
        next_step=None,
        versions=(),
        open=None,
        earlier=(),
    )


class FakeMonitoring:
    """Keeps everything in memory."""

    def __init__(self) -> None:
        self.watches: dict[str, LineWatch] = {
            CLAIMS_LINE_ID: LineWatch(
                line_id=CLAIMS_LINE_ID,
                line_name="Sample: Claims triage",
                project_id=CLAIMS_PROJECT_ID,
                state=WatchState.FINE,
                reason="Sample: the last check of each live version was fine.",
                schedule=WatchSchedule(),
                next_check_at=_NOW + timedelta(hours=17),
                live_versions=("v3",),
                running=None,
                last=_CHECK,
                alerts=(),
            ),
            FRAUD_LINE_ID: LineWatch(
                line_id=FRAUD_LINE_ID,
                line_name="Sample: Fraud notes",
                project_id=CLAIMS_PROJECT_ID,
                state=WatchState.NO_LIVE_VERSION,
                reason="Sample: no version answers real users.",
                schedule=WatchSchedule(),
                next_check_at=None,
                live_versions=(),
                running=None,
                last=None,
                alerts=(),
            ),
        }
        self.traffics: dict[str, TrafficWatch] = {
            CLAIMS_LINE_ID: _TRAFFIC,
            FRAUD_LINE_ID: _no_traffic(FRAUD_LINE_ID, "Sample: Fraud notes"),
        }
        self.step_backs: dict[str, StepBackWatch] = {
            CLAIMS_LINE_ID: replace(
                _no_step_back(CLAIMS_LINE_ID, "Sample: Claims triage"), versions=(_HEALTH,)
            ),
            FRAUD_LINE_ID: _no_step_back(FRAUD_LINE_ID, "Sample: Fraud notes"),
        }
        self.kept_points: dict[str, list[TrafficPoint]] = {CLAIMS_LINE_ID: [_INPUTS, _QUALITY]}
        self.kept_checks: list[LiveCheck] = [_CHECK]
        self.kept_alerts: list[WatchAlert] = []

    def raise_sample(self, kind: AlertKind, line_id: str = CLAIMS_LINE_ID) -> WatchAlert:
        """Give a line an open alert."""
        alert = WatchAlert(
            id=new_id(),
            kind=kind,
            title="Sample: Claims triage, v3 got worse"
            if kind is AlertKind.WORSE
            else "Sample: something about v3 needs attention",
            detail="Sample: 71.0% of 60 cases about motor claims are right now.",
            next_step="Open the check, and look at the cases that fail now.",
            findings=(
                CheckFinding(
                    key="drop:Sample: Motor",
                    title="Clearly worse than at the start: “Sample: Motor”",
                    detail="71.0% of 60 cases are right now. At the start it was 90.0%.",
                    slice="Sample: Motor",
                ),
            )
            if kind is AlertKind.WORSE
            else (),
            line_id=line_id,
            version_id=LIVE_VERSION_ID,
            check_id=SAMPLE_CHECK_ID,
            count=1,
            first_at=_NOW,
            last_at=_NOW,
            is_open=True,
        )
        self.kept_alerts.insert(0, alert)
        watch = self.watch(line_id)
        self.watches[line_id] = replace(
            watch,
            state=WatchState.NEEDS_ATTENTION,
            reason=alert.title,
            alerts=(alert, *watch.alerts),
        )
        return alert

    def change_inputs(self, line_id: str = CLAIMS_LINE_ID) -> TrafficPoint:
        """People ask something else, with an open alert."""
        self.watch(line_id)
        point = replace(
            _INPUTS,
            state=PointState.CHANGED,
            reason="Sample: the task “claims-appeal” makes up 16% of the requests, and it was 0%.",
            moves=(
                InputMove(
                    kind=InputKind.TASK,
                    value="claims-appeal",
                    label="claims-appeal",
                    share=0.16,
                    start_share=0.0,
                ),
            ),
        )
        self.kept_points.setdefault(line_id, []).insert(0, point)
        self.traffics[line_id] = replace(self.traffics[line_id], inputs=point)
        self.raise_sample(AlertKind.INPUTS_CHANGED, line_id)
        return point

    def watch(self, line_id: str) -> LineWatch:
        if line_id not in self.watches:
            raise LineNotWatchedError
        return self.watches[line_id]

    def alerts(
        self, *, line_id: str | None = None, only_open: bool = True, limit: int = DEFAULT_LIMIT
    ) -> Sequence[WatchAlert]:
        return [
            alert
            for alert in self.kept_alerts
            if line_id in (None, alert.line_id) and (alert.is_open or not only_open)
        ][:limit]

    def checks(self, line_id: str, *, limit: int = DEFAULT_LIMIT) -> Sequence[LiveCheck]:
        return [check for check in self.kept_checks if check.line_id == line_id][:limit]

    def check_now(self, line_id: str) -> Sequence[LiveCheck]:
        watch = self.watch(line_id)
        if not watch.live_versions:
            raise NothingToCheckError
        if watch.running is None:
            check = replace(_CHECK, id=new_id(), state=CheckState.WAITING, by_hand=True, parts=())
            self.kept_checks.insert(0, check)
            self.watches[line_id] = watch = replace(watch, running=check)
        return [] if watch.running is None else [watch.running]

    def traffic(self, line_id: str) -> TrafficWatch:
        if line_id not in self.traffics:
            raise LineNotWatchedError
        return self.traffics[line_id]

    def points(
        self,
        line_id: str,
        kind: TrafficKind,
        *,
        version_id: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Sequence[TrafficPoint]:
        self.traffic(line_id)
        return [
            point
            for point in self.kept_points.get(line_id, [])
            if point.kind is kind and version_id in (None, point.version_id)
        ][:limit]

    def step_back(self, line_id: str) -> StepBackWatch:
        if line_id not in self.step_backs:
            raise LineNotWatchedError
        return self.step_backs[line_id]

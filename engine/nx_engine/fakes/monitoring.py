"""Stand-in for `monitoring`. Everything it returns is made up.

One model line has a live version whose last check was fine. A test can change `watches`, or call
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
    LineNotWatchedError,
    LineWatch,
    LiveCheck,
    NothingToCheckError,
    PartResult,
    StartKind,
    Trend,
    WatchAlert,
    WatchSchedule,
    WatchState,
)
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

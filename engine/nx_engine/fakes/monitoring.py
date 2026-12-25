"""Stand-in for `monitoring`. Everything it returns is made up.

One model line has a live version whose last check was fine, and live traffic without a change. A
test can change `watches`, `traffics` and `kept_points`, or call
`fake.raise_sample(AlertKind.WORSE)`. A refresh runs until a test calls `fake.end_refresh()`.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from nx_engine.contracts.monitoring import (
    DEFAULT_LIMIT,
    AlertKind,
    CaseWatch,
    ChangedDocument,
    CheckFinding,
    CheckState,
    DocumentEffect,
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
    Refresh,
    RefreshNote,
    RefreshNotPossibleError,
    RefreshPlan,
    RefreshRules,
    RefreshState,
    RefreshStep,
    RefreshTrigger,
    RefreshWatch,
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
        project_id=CLAIMS_PROJECT_ID,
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


_PLAN = RefreshPlan(
    line_id=CLAIMS_LINE_ID,
    version_id=LIVE_VERSION_ID,
    version_name="v3",
    documents=(
        ChangedDocument(
            id="01900000-0000-7000-8001-000000000003",
            name="Sample guide 3.pdf",
            effect=DocumentEffect.CHANGED,
            detail="Version 1 is now version 2.",
            rows=10,
        ),
    ),
    documents_total=12,
    rows_total=120,
    rows_of_changed=10,
    rows_out=1,
    rows_new=1,
    rows_kept=24,
    passages_new=0,
    documents_uncut=0,
    goes_on=True,
    start_reason="Sample: the training goes on from v3.",
)


def _nothing_live(line_id: str) -> RefreshPlan:
    return RefreshPlan(
        line_id=line_id,
        version_id=None,
        version_name=None,
        documents=(),
        documents_total=0,
        rows_total=0,
        rows_of_changed=0,
        rows_out=0,
        rows_new=0,
        rows_kept=0,
        passages_new=0,
        documents_uncut=0,
        goes_on=False,
        start_reason="",
        problem="No version is live.",
        next_step="Release a version. Until then train a new one.",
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
        self.plans: dict[str, RefreshPlan] = {
            CLAIMS_LINE_ID: _PLAN,
            FRAUD_LINE_ID: _nothing_live(FRAUD_LINE_ID),
        }
        self.refreshes: dict[str, RefreshWatch] = {
            line_id: RefreshWatch(
                line_id=line_id,
                rules=RefreshRules(),
                current=None,
                last=None,
                changed_since=_NOW if plan.documents else None,
                changed_count=len(plan.documents),
                looked_at=_NOW,
                due_at=None,
            )
            for line_id, plan in self.plans.items()
        }
        self.case_watches: dict[str, CaseWatch] = {
            line_id: CaseWatch(
                line_id=line_id,
                looked_at=_NOW,
                problem=None,
                to_decide=0,
                only_wording=0,
                new_rules=0,
                to_apply=0,
                blind_cases=0,
                not_compared=(),
            )
            for line_id in (CLAIMS_LINE_ID, FRAUD_LINE_ID)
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

    def test_cases(self, line_id: str) -> CaseWatch:
        if line_id not in self.case_watches:
            raise LineNotWatchedError
        return self.case_watches[line_id]

    def refresh(self, line_id: str) -> RefreshWatch:
        if line_id not in self.refreshes:
            raise LineNotWatchedError
        return self.refreshes[line_id]

    def plan_refresh(
        self,
        line_id: str,
        *,
        from_the_start: bool = False,
        without_documents: Collection[str] = (),
    ) -> RefreshPlan:
        if line_id not in self.plans:
            raise LineNotWatchedError
        plan = self.plans[line_id]
        if plan.version_id is None:
            return plan
        if self.refreshes[line_id].current is not None:
            why = "A refresh of this model line runs already."
            return replace(plan, problem=why, next_step="Look at how far it is, or stop it.")
        if from_the_start or without_documents:
            kept = plan.rows_total - plan.rows_out
            why = "Sample: the training starts from the base model."
            return replace(plan, goes_on=False, rows_kept=kept, start_reason=why)
        return plan

    def start_refresh(
        self,
        line_id: str,
        *,
        reason: str = "",
        from_the_start: bool = False,
        without_documents: Collection[str] = (),
    ) -> Refresh:
        """It stays at its training until a test calls ``end_refresh``."""
        plan = self.plan_refresh(
            line_id, from_the_start=from_the_start, without_documents=without_documents
        )
        if plan.problem is not None or plan.version_id is None or plan.version_name is None:
            raise RefreshNotPossibleError(plan.problem or "", next_step=plan.next_step or "")
        said = reason or "Sample person started it."
        refresh = Refresh(
            id=new_id(),
            line_id=line_id,
            project_id=CLAIMS_PROJECT_ID,
            trigger=RefreshTrigger.PERSON,
            trigger_detail=said,
            started_by="Sample person",
            from_version_id=plan.version_id,
            from_version_name=plan.version_name,
            goes_on=plan.goes_on,
            state=RefreshState.RUNNING,
            step=RefreshStep.TRAINING,
            reason="Sample: the candidate is trained.",
            next_step=None,
            screen_path=None,
            can_go_on=False,
            tries=0,
            next_at=None,
            dataset_version_id=None,
            run_id=None,
            version_id=None,
            evaluation_run_id=None,
            started_at=_NOW,
            ended_at=None,
            notes=(RefreshNote(at=_NOW, step=RefreshStep.TEST_CASES, text=said),),
        )
        watch = self.refreshes[line_id]
        self.refreshes[line_id] = replace(watch, current=refresh, changed_since=None)
        return refresh

    def end_refresh(
        self,
        state: RefreshState = RefreshState.CANDIDATE,
        reason: str = "Sample: v4 is ready, and waits for a decision about its release.",
        line_id: str = CLAIMS_LINE_ID,
    ) -> Refresh:
        """The one that runs ends like this."""
        watch = self.refreshes[line_id]
        assert watch.current is not None, "start one first"
        ended = replace(watch.current, state=state, reason=reason, ended_at=_NOW)
        self.refreshes[line_id] = replace(watch, current=None, last=ended)
        return ended

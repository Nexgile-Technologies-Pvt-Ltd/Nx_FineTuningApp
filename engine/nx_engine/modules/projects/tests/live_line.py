"""A made-up model line that has answered real users for 90 days. Every number is invented.

What is planted, so that the tests and the screen have something to find:

* On 6 November v3 replaces v2, and the quality falls from about 88% to about 74%.
* Three minutes later another routing policy becomes active. Both changes can be opened.
* On 20 October the judge changes, so the days before and after cannot be compared.
* On 17 November nobody sends a request.
* Before 3 October a rule has removed the results of the live answers.
* From 1 December the baseline is cheaper, so each request saves less.
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from math import sqrt
from typing import Any

from nx_engine.contracts.cost import (
    Activity,
    Cost,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.monitoring import (
    InputKind,
    InputMove,
    Monitoring,
    PointState,
    TrafficKind,
    TrafficPoint,
)
from nx_engine.contracts.pricing import GpuUsage, Money, Pricing
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.router import ModelKind, Result, Router
from nx_engine.contracts.security import LOCAL_USER, THE_APP, Actor, Audit, AuditResult
from nx_engine.core import registry
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.monitoring import FakeMonitoring
from nx_engine.fakes.pricing import (
    SAMPLE_GPU,
    SAMPLE_GPU_PRICES,
    SAMPLE_OWN_GPU,
    FakePricing,
)
from nx_engine.fakes.registry import LIVE_VERSION_ID, ROLLBACK_VERSION_ID, FakeRegistry
from nx_engine.fakes.router import (
    CLAIMS_LINE_ID,
    CLAIMS_PROJECT_ID,
    CLAIMS_TASK,
    FRONTIER_TARGET_ID,
    FakeRouter,
)
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.projects.timeline.span import midnight

DAY = timedelta(days=1)
NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
LAST = datetime(2026, 12, 25, tzinfo=UTC)
FIRST = LAST - 90 * DAY
V2, V3 = ROLLBACK_VERSION_ID, LIVE_VERSION_ID
SOURCE_ID = "01900000-0000-7000-8000-000000000501"

SWITCH = datetime(2026, 11, 6, 10, 0, tzinfo=UTC)
MOVE = SWITCH - 5 * DAY
NEW_JUDGE = datetime(2026, 10, 20, 1, 0, tzinfo=UTC)
QUIET_DAY = datetime(2026, 11, 17, tzinfo=UTC)
REMOVED_BEFORE = datetime(2026, 10, 3, tzinfo=UTC)
NEW_QUESTIONS = datetime(2026, 12, 8, tzinfo=UTC)

SCORED_A_DAY = 10
GOOD = {V2: 0.88, V3: 0.74}


class LiveLine:
    """The stand-ins of all modules that the timeline asks, filled with the story above."""

    def __init__(self) -> None:
        self.audit = FakeAudit()
        self.router = FakeRouter(with_log=False)
        self.pricing = FakePricing(
            gpu_prices=[replace(it, starts_on=date(2026, 1, 1)) for it in SAMPLE_GPU_PRICES]
        )
        self.cost = FakeCost(self.pricing)
        self.monitoring = FakeMonitoring()
        self.registry = FakeRegistry()
        self._sample = FakeRouter().entries[0]
        self._chance = random.Random(56)

    def provide(self) -> None:
        active = registry.current()
        active.provide(Audit, self.audit)
        active.provide(Router, self.router)
        active.provide(Cost, self.cost)
        active.provide(Pricing, self.pricing)
        active.provide(Monitoring, self.monitoring)
        active.provide(Registry, self.registry)

    def tell_the_story(self) -> None:
        self._traffic()
        self._scores()
        self._questions()
        self._log()

    # What a test can add one by one

    def note(
        self,
        at: datetime,
        action: str,
        object_id: str = CLAIMS_LINE_ID,
        details: Mapping[str, Any] | None = None,
        *,
        object_type: str = "model_line",
        project_id: str | None = None,
        actor: Actor = LOCAL_USER,
        result: AuditResult = AuditResult.SUCCEEDED,
    ) -> str:
        entry = self.audit.record(
            action,
            object_type,
            object_id,
            details,
            project_id=project_id,
            actor=actor,
            result=result,
        )
        self.audit.entries[-1] = replace(entry, at=at)
        return entry.id

    def requests(self, day: datetime, count: int, version: str | None, **more: Any) -> None:
        """1,000 tokens in and 200 out each, in the morning. Without a version, the frontier
        model answers."""
        for number in range(count):
            values: dict[str, Any] = {
                "id": f"01900000-0000-7000-9300-{len(self.router.entries):012d}",
                "at": day + timedelta(hours=8, minutes=number),
                "decision": replace(self._sample.decision, target_id=version or FRONTIER_TARGET_ID),
                "kind": ModelKind.TUNED if version else ModelKind.FRONTIER,
                "line_id": CLAIMS_LINE_ID if version else None,
                "version_id": version,
                "input_tokens": 1_000,
                "cached_input_tokens": None,
                "output_tokens": 200,
                "cost": Money.zero("USD") if version else Money.from_decimal("0.01", "USD"),
                "is_test": False,
                "result": Result.ANSWERED,
            }
            self.router.entries.append(replace(self._sample, **(values | more)))

    def gpu(self, day: datetime, seconds: int) -> None:
        self.cost.record(
            CostEntry(
                key=f"gpu {day}",
                occurred_at=day + timedelta(hours=8),
                scope=CostScope(
                    activity=Activity.SERVING, project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID
                ),
                source=CostSource(SourceKind.JOB, "sample-server"),
                item=SAMPLE_GPU,
                path=SAMPLE_OWN_GPU,
                usage=GpuUsage(1, seconds),
            )
        )

    def score(
        self, version: str, until: datetime, good: int, size: int, *, days: int = 7, **more: Any
    ) -> None:
        """What the days up to `until` show together, as `monitoring` keeps it."""
        low, high = _wilson(good, size) if size else (None, None)
        point = TrafficPoint(
            kind=TrafficKind.QUALITY,
            version_id=version,
            version_name={V2: "v2", V3: "v3"}[version],
            since=until - days * DAY,
            until=until,
            size=size,
            good=good,
            rate=good / size if size else None,
            low=low,
            high=high,
            state=PointState.NO_CLEAR_CHANGE,
            reason=f"Sample: {good} of {size} answers are as good as those of the reference.",
        )
        self._keep(replace(point, **more))

    def questions(self, until: datetime, **more: Any) -> None:
        point = TrafficPoint(
            kind=TrafficKind.INPUTS,
            since=until - 7 * DAY,
            until=until,
            size=210,
            state=PointState.NO_CLEAR_CHANGE,
            reason="Sample: people ask the same as at the start.",
        )
        self._keep(replace(point, **more))

    def _keep(self, point: TrafficPoint) -> None:
        """The newest first, as `monitoring` answers."""
        kept = self.monitoring.kept_points.setdefault(CLAIMS_LINE_ID, [])
        kept.append(point)
        kept.sort(key=lambda it: it.until, reverse=True)

    # The story

    def _traffic(self) -> None:
        self.monitoring.kept_points[CLAIMS_LINE_ID] = []
        for number in range(90):
            day = FIRST + number * DAY
            if day == QUIET_DAY:
                continue
            busy = 24 if day.weekday() >= 5 else 30
            half = busy // 2
            if day >= midnight(SWITCH):
                old, new = 0, round(busy * 0.6)
            elif day >= midnight(MOVE):
                old, new = half - 2, 2
            else:
                old, new = half, 0
            self.requests(day, old, V2)
            self.requests(day, new, V3)
            self.requests(day, busy - old - new, None)
            self.gpu(day, 36)

    def _scores(self) -> None:
        by_day: dict[datetime, dict[str, int]] = {}
        for number in range(90):
            day = FIRST + number * DAY
            if day == QUIET_DAY or day < REMOVED_BEFORE:
                continue
            version = V3 if day >= midnight(SWITCH) else V2
            good = sum(self._chance.random() < GOOD[version] for _ in range(SCORED_A_DAY))
            by_day[day] = {version: good}
        for number in range(1, 91):
            until = FIRST + number * DAY
            for version in (V2, V3):
                days = [
                    day
                    for day in by_day
                    if version in by_day[day]
                    and until - 7 * DAY <= day < until
                    and (day >= midnight(NEW_JUDGE) - DAY) == (until >= midnight(NEW_JUDGE))
                ]
                if len(days) >= 3:
                    good = sum(by_day[day][version] for day in days)
                    self.score(version, until, good, SCORED_A_DAY * len(days))

    def _questions(self) -> None:
        for number in range(8, 91):
            until = FIRST + number * DAY
            if until <= NEW_QUESTIONS:
                self.questions(until)
                continue
            share = min(0.24, 0.10 + 0.02 * (until - NEW_QUESTIONS).days)
            self.questions(
                until,
                state=PointState.CHANGED,
                reason=f"Sample: the task “claims-appeal” makes up {share:.0%} of the requests, "
                "and it was 0%.",
                moves=(
                    InputMove(
                        kind=InputKind.TASK,
                        value="claims-appeal",
                        label="claims-appeal",
                        share=share,
                        start_share=0.0,
                    ),
                ),
            )

    def _log(self) -> None:
        quality = {"kind": "quality", "since": "2026-10-20T00:00:00+00:00"}
        self.note(
            FIRST - 60 * DAY,
            "monitoring.comparison_started",
            details={**quality, "reason": "The first scored answers."},
            actor=THE_APP,
        )
        self.note(
            datetime(2026, 12, 1, 2, tzinfo=UTC),
            "security.data_removed_by_rule",
            "live answers",
            {"what": "quality", "before": REMOVED_BEFORE.isoformat(), "rule_days": 60},
            object_type="time_limit",
            project_id=CLAIMS_PROJECT_ID,
            actor=THE_APP,
        )
        self.note(
            NEW_JUDGE,
            "monitoring.comparison_started",
            details={
                **quality,
                "reason": "The judge changed from Sample: Judge A to Sample: Judge B.",
            },
            actor=THE_APP,
        )
        self.note(
            MOVE,
            "router.move_started",
            "move-1",
            {
                "task": CLAIMS_TASK,
                "from_target_id": V2,
                "to_target_id": V3,
                "percent": 10,
                "reason": "v3 did better on the test set.",
            },
            object_type="rollout",
        )
        self.note(
            SWITCH,
            "serving.switched",
            details={
                "from_version_id": V2,
                "to_version_id": V3,
                "had_break": False,
                "reason": "v3 did better on the test set.",
            },
            project_id=CLAIMS_PROJECT_ID,
        )
        self.note(
            SWITCH + timedelta(minutes=3),
            "router.policy_activated",
            "policy-2",
            {"number": 2, "number_before": 1, "reason": "Send more claims to v3."},
            object_type="policy",
        )
        self.note(
            datetime(2026, 11, 24, 6, tzinfo=UTC),
            "sources.sync_finished",
            SOURCE_ID,
            {"sync_id": "sync-1", "added_count": 12, "changed_count": 3, "deleted_count": 0},
            object_type="source",
            project_id=CLAIMS_PROJECT_ID,
            actor=THE_APP,
        )


def _wilson(good: int, size: int, z: float = 1.959964) -> tuple[float, float]:
    share, square = good / size, z * z
    middle = (share + square / (2 * size)) / (1 + square / size)
    half = z / (1 + square / size) * sqrt(share * (1 - share) / size + square / (4 * size * size))
    return max(0.0, middle - half), min(1.0, middle + half)

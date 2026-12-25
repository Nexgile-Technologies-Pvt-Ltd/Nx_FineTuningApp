"""A workspace with a real ledger, and stand-ins for the router, the baselines and the registry.
The month in it comes from `fixtures/cost/savings-december.json`, and all of it is made up."""

from __future__ import annotations

import itertools
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    CostEntry,
    CostScope,
    CostSource,
    GpuLineUse,
    GpuTime,
    SourceKind,
)
from nx_engine.contracts.fit import CostBaseline
from nx_engine.contracts.pricing import Money, TokenUsage
from nx_engine.contracts.router import (
    Candidate,
    Decision,
    DecisionEntry,
    ModelKind,
    Result,
    Verdict,
)
from nx_engine.fakes.fit import FakeFit
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_GPU,
    SAMPLE_LARGE,
    SAMPLE_OWN_GPU,
    FakePricing,
)
from nx_engine.fakes.projects import (
    CLAIMS_LINE_ID,
    CLAIMS_PROJECT_ID,
    FRAUD_LINE_ID,
    SERVICE_LINE_ID,
    FakeProjects,
)
from nx_engine.fakes.registry import FakeRegistry
from nx_engine.fakes.router import FakeRouter
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.cost.finance.month import Month
from nx_engine.modules.cost.savings.read import Sources
from nx_engine.modules.cost.service import CostService

FIXTURE = Path(__file__).parents[5] / "fixtures" / "cost" / "savings-december.json"
LINES = {"claims": CLAIMS_LINE_ID, "fraud": FRAUD_LINE_ID, "service": SERVICE_LINE_ID}
DECEMBER = Month(2026, 12)
VERSIONS = {CLAIMS_LINE_ID: "sample-claims-v1", FRAUD_LINE_ID: "sample-fraud-v1"}


def read_month() -> dict[str, Any]:
    found = json.loads(FIXTURE.read_text("utf-8"))
    assert isinstance(found, dict)
    return found


def micros(units: str | None) -> int | None:
    return None if units is None else Money.from_decimal(units, "USD").micros


def baseline(
    line_id: str,
    frozen_at: datetime,
    *,
    number: int = 1,
    rates: tuple[str, str | None, str] = ("2.00", "0.50", "10.00"),
    cached_share: str = "0.4",
    currency: str = "USD",
) -> CostBaseline:
    """What the old model cost for 1M tokens: input, cached input and output."""
    return CostBaseline(
        id=f"sample-baseline-{line_id}-{number}",
        line_id=line_id,
        number=number,
        frozen_at=frozen_at,
        frozen_by="Sample User",
        reason="",
        model="sample-old-model",
        path=SAMPLE_DIRECT,
        currency=currency,
        input_micros=micros(rates[0]) or 0,
        cached_input_micros=micros(rates[1]),
        output_micros=micros(rates[2]) or 0,
        price_id="sample-price",
        source_url=None,
        read_on=frozen_at.date(),
        tokens_per_month=330_000_000,
        input_share=Decimal("0.9"),
        cached_share_of_input=Decimal(cached_share),
        volume_note="Sample",
        cost_per_month=Money(1, currency),
    )


class Baselines(FakeFit):
    def __init__(self) -> None:
        self.of: dict[str, list[CostBaseline]] = {}

    def freeze(self, one: CostBaseline) -> None:
        self.of.setdefault(one.line_id, []).insert(0, one)

    def baselines(self, line_id: str) -> tuple[CostBaseline, ...]:
        return tuple(self.of.get(line_id, ()))


@dataclass
class SavingsWorld:
    now: datetime = field(default_factory=lambda: datetime(2027, 1, 5, 9, 0, tzinfo=UTC))
    router: FakeRouter | None = field(default_factory=lambda: FakeRouter(with_log=False))
    projects: FakeProjects = field(default_factory=FakeProjects)
    pricing: FakePricing = field(default_factory=FakePricing)
    audit: FakeAudit = field(default_factory=FakeAudit)
    fit: Baselines = field(default_factory=Baselines)

    def __post_init__(self) -> None:
        self._numbers = itertools.count(1)
        self.cost = CostService(
            self.pricing,
            self.projects,
            self.audit,
            now=lambda: self.now,
            sources=Sources(
                fit=lambda: self.fit,
                router=lambda: self.router,
                versions=lambda: _Versions(),
            ),
        )
        self.savings = self.cost.net_savings

    def at(self, day: int | date, hour: int = 12) -> datetime:
        if isinstance(day, int):
            day = date(2026, 12, day)
        return datetime(day.year, day.month, day.day, hour, tzinfo=UTC)

    def ask(
        self,
        line_id: str | None,
        at: datetime,
        *,
        result: Result = Result.ANSWERED,
        tokens: tuple[int, int | None, int] | None = (1_000_000, 100_000, 100_000),
        instead_of: str | None = None,
        path: str = THIS_COMPUTER,
        item: str | None = None,
        project_id: str = CLAIMS_PROJECT_ID,
    ) -> DecisionEntry:
        """One request, as the router writes it to its log and hands it to the ledger. ``tokens``
        are the input, the cached part of it and the output."""
        assert self.router is not None
        number = next(self._numbers)
        version_id = VERSIONS.get(line_id) if line_id else None
        failed = [_failed(VERSIONS[instead_of])] if instead_of else []
        cost = None
        key = f"01900000-0000-7000-9300-{number:012d}"
        if tokens is not None:
            entry = CostEntry(
                key=key,
                occurred_at=at,
                scope=CostScope(activity=Activity.SERVING, project_id=project_id, line_id=line_id),
                source=CostSource(SourceKind.REQUEST, key),
                item=item or version_id or SAMPLE_LARGE,
                path=path if line_id else SAMPLE_DIRECT,
                usage=TokenUsage(tokens[0], tokens[2], tokens[1]),
            )
            cost = self.cost.record(entry).entry.amount
        made = DecisionEntry(
            id=key,
            at=at,
            decision=Decision(
                policy_version_id="sample-policy",
                policy_number=1,
                agent_id="sample-agent",
                task="sample",
                rule_ids=(),
                candidates=tuple(failed),
                reason="Sample",
                target_id=version_id or "sample-frontier",
            ),
            result=result,
            project_id=project_id,
            line_id=line_id,
            version_id=version_id,
            kind=ModelKind.TUNED if line_id else ModelKind.FRONTIER,
            error_code="router.model_unavailable" if result is Result.FAILED else None,
            input_tokens=tokens[0] if tokens else None,
            cached_input_tokens=tokens[1] if tokens else None,
            output_tokens=tokens[2] if tokens else None,
            cost=cost,
        )
        self.router.entries.append(made)
        return made

    def serve(
        self,
        at: datetime,
        tokens: Mapping[str, int],
        *,
        seconds: int = 3600,
        busy: int | None = 3600,
        path: str = SAMPLE_OWN_GPU,
        key: str | None = None,
    ) -> GpuTime:
        """A server with these lines on it. The sample GPU costs $4.00 an hour."""
        time = GpuTime(
            key=key or f"sample-server:{next(self._numbers)}",
            started_at=at,
            seconds=seconds,
            busy_seconds=busy,
            gpu=SAMPLE_GPU,
            path=path,
            lines=tuple(GpuLineUse(line_id, used) for line_id, used in tokens.items()),
            source=CostSource(SourceKind.JOB, "sample-server"),
        )
        self.cost.record_gpu_time(time)
        return time

    def pay(
        self,
        line_id: str,
        activity: Activity,
        at: datetime,
        amount: str | None,
        currency: str = "USD",
    ) -> str:
        """A cost with an amount from a bill, or one whose price nobody knows."""
        key = f"sample-cost-{next(self._numbers)}"
        entry = CostEntry(
            key=key,
            occurred_at=at,
            scope=CostScope(activity=activity, line_id=line_id, job_id=key),
            source=CostSource(SourceKind.JOB, key),
            item="sample-unpriced",
            path=SAMPLE_DIRECT,
            usage=TokenUsage(1000, 0),
            measured_amount=None if amount is None else Money.from_decimal(amount, currency),
        )
        return self.cost.record(entry).entry.id

    def play(self, month: Mapping[str, Any]) -> None:
        """Everything in the fixture."""
        for name, given in month["baselines"].items():
            frozen = datetime.fromisoformat(given["frozen_on"]).replace(tzinfo=UTC)
            rates = (
                given["input_usd_per_1m"],
                given["cached_input_usd_per_1m"],
                given["output_usd_per_1m"],
            )
            self.fit.freeze(
                baseline(
                    LINES[name], frozen, rates=rates, cached_share=given["cached_share_of_input"]
                )
            )
        for cost in month["costs_of_making_the_model"]:
            day = date.fromisoformat(cost["day"])
            self.pay(LINES[cost["line"]], Activity(cost["activity"]), self.at(day), cost["usd"])
        for day_number in range(1, month["days"] + 1):
            start = self.at(day_number, 8)
            for asked in month["requests_each_day"]:
                for n in range(asked["count"]):
                    self.ask(
                        LINES[asked["line"]],
                        start + timedelta(minutes=n),
                        result=Result(asked["result"]),
                        tokens=(asked["input"], asked["cached"], asked["output"]),
                    )
            for n, hour in enumerate(month["gpu_hours_each_day"]):
                self.serve(
                    start + timedelta(hours=n),
                    {LINES[name]: used for name, used in hour["tokens"].items()},
                    busy=hour["busy_seconds"],
                )
        other = month["answered_by_another_model"]
        for day_number in other["days"]:
            self.ask(
                None,
                self.at(day_number, 15),
                result=Result.ANSWERED_BY_FALLBACK,
                tokens=(other["input"], 0, other["output"]),
                instead_of=LINES[other["line"]],
            )


class _Versions(FakeRegistry):
    """Knows which line a version belongs to."""

    def get(self, version_id: str) -> Any:
        for line_id, known in VERSIONS.items():
            if known == version_id:
                return _Version(line_id)
        return super().get(version_id)


@dataclass(frozen=True)
class _Version:
    line_id: str


def _failed(version_id: str) -> Candidate:
    return Candidate(
        target_id=version_id,
        target_name="Sample tuned model",
        kind=ModelKind.TUNED,
        verdict=Verdict.FAILED,
        reason_code="router.model_failed",
        reason="Sample: it did not answer.",
        version_id=version_id,
    )


def in_usd(amounts: Mapping[str, str | None], names: Sequence[str]) -> dict[str, Money | None]:
    return {
        name: None if (given := amounts[name]) is None else Money.from_decimal(given, "USD")
        for name in names
    }

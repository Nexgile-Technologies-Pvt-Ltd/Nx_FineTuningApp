"""Routes of `monitoring`. The app adds `/api/v1/monitoring` in front of each path."""

from __future__ import annotations

from dataclasses import fields
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.monitoring import (
    CheckEvery,
    ExpectedChange,
    InputKind,
    LineWatch,
    LiveCheck,
    LiveSampleSettings,
    StepBack,
    StepBackRules,
    StepBackWatch,
    TrafficKind,
    TrafficPoint,
    TrafficStart,
    TrafficWatch,
    WatchAlert,
    WatchSchedule,
)
from nx_engine.contracts.security import Actor, Security
from nx_engine.core import registry as modules
from nx_engine.core.types import ContractModel, Id, Money, UtcDatetime
from nx_engine.modules.monitoring.api_cases import router as cases_router
from nx_engine.modules.monitoring.api_refresh import router as refresh_router
from nx_engine.modules.monitoring.api_removals import router as removals_router
from nx_engine.modules.monitoring.live import MOST_A_DAY
from nx_engine.modules.monitoring.schedule import LONGEST_LIMIT, SHORTEST_LIMIT
from nx_engine.modules.monitoring.service import the_service

router = APIRouter()
router.include_router(refresh_router)
router.include_router(cases_router)
router.include_router(removals_router)

Limit = Annotated[int, Query(ge=1, le=500)]


def _who() -> Actor:
    return modules.get(Security).identity.current()


@router.get("/lines")
def list_watches(project_id: Id | None = None) -> list[LineWatch]:
    """List every model line with its next check, also those that nobody watches."""
    return the_service().list_watches(project_id)


@router.get("/lines/{line_id}")
def get_watch(line_id: Id) -> LineWatch:
    """Return the schedule, the next check, the last one and the open alerts of a model line."""
    return the_service().watch(line_id)


class ScheduleRequest(ContractModel):
    """When a model line is checked."""

    every: CheckEvery
    at: str = Field(pattern=r"^\d\d:\d\d$")
    """Hours and minutes, by the clock of the computer on which the engine runs."""
    weekday: int = Field(ge=0, le=6)
    """0 is Monday."""
    test_set_id: Id | None = None
    time_limit_minutes: int = Field(ge=SHORTEST_LIMIT, le=LONGEST_LIMIT)
    is_on: bool = True
    off_reason: str | None = Field(default=None, max_length=2000)


@router.put(
    "/lines/{line_id}/schedule",
    openapi_extra={"x-audit": ["monitoring.schedule_changed"]},
)
def set_watch_schedule(line_id: Id, body: ScheduleRequest) -> LineWatch:
    """Change when a model line is checked, or turn its checks off with a reason."""
    return the_service().set_schedule(line_id, WatchSchedule(**body.model_dump()), actor=_who())


@router.get("/lines/{line_id}/checks")
def list_checks(line_id: Id, limit: Limit = 50) -> list[LiveCheck]:
    """List the checks of a model line, the newest first."""
    service = the_service()
    service.watch(line_id)
    return list(service.checks(line_id, limit=limit))


@router.post(
    "/lines/{line_id}/checks",
    openapi_extra={"x-audit": ["monitoring.check_requested"]},
)
def check_line_now(line_id: Id) -> list[LiveCheck]:
    """Check the live versions of a model line now. A check that waits or runs is used again."""
    return list(the_service().check_now(line_id))


@router.get("/checks/{check_id}")
def get_check(check_id: Id) -> LiveCheck:
    """Return one check with the result of each part of the test set."""
    return the_service().get_check(check_id)


class TestSetChoice(ContractModel):
    """A test set that the checks of a line can use."""

    __test__ = False

    id: Id
    name: str
    version: int
    cases: int
    """Without the blind ones, which a check at a set time never uses."""


@router.get("/lines/{line_id}/test-sets")
def list_test_set_choices(line_id: Id) -> list[TestSetChoice]:
    """List the test sets of a model line."""
    the_service().line(line_id)  # says so when the caller has no such line
    return [
        TestSetChoice(id=it.id, name=it.name, version=it.version, cases=it.open_cases)
        for it in modules.get(Evaluation).list_test_sets(line_id)
    ]


@router.get("/alerts")
def list_alerts(
    line_id: Id | None = None, only_open: bool = True, limit: Limit = 50
) -> list[WatchAlert]:
    """List the alerts, the one that came up last first."""
    return list(the_service().alerts(line_id=line_id, only_open=only_open, limit=limit))


@router.get("/alerts/not-shown")
def list_alerts_to_show() -> list[WatchAlert]:
    """List the open alerts that the operating system has not shown yet."""
    return the_service().alert_book.not_shown()


class AlertsShown(ContractModel):
    alert_ids: list[Id] = Field(min_length=1, max_length=500)


@router.post(
    "/alerts/shown",
    status_code=204,
    openapi_extra={"x-audit": "It says only that a note was on the screen, and changes no data."},
)
def mark_alerts_shown(body: AlertsShown) -> None:
    """Say that the operating system has shown these alerts, so that it does so only once."""
    the_service().alert_book.mark_shown(body.alert_ids)


class CloseAlertRequest(ContractModel):
    reason: str = Field(min_length=1, max_length=2000)


@router.post("/alerts/{alert_id}/close", openapi_extra={"x-audit": ["monitoring.alert_closed"]})
def close_alert(alert_id: Id, body: CloseAlertRequest) -> WatchAlert:
    """Close an alert with a reason. When the problem comes up again, it makes a new one."""
    return the_service().close_alert(alert_id, reason=body.reason, actor=_who())


# Live traffic (MON-3)


class LiveTrafficView(ContractModel):
    """What the live traffic of a model line says now."""

    line_id: Id
    line_name: str
    project_id: Id
    inputs: TrafficPoint | None
    inputs_start: TrafficStart | None
    words_problem: str | None
    quality: list[TrafficPoint]
    quality_start: TrafficStart | None
    sample: LiveSampleSettings
    scoring_problem: str | None
    scoring_next_step: str | None
    waiting: int
    budget: Money | None
    """For a month."""
    spent: Money | None
    """In this month, rounded."""
    expected: list[ExpectedChange]


def _money(amount: pricing.Money | None) -> Money | None:
    if amount is None:
        return None
    return Money(amount_micros=amount.rounded().micros, currency=amount.currency)


def _view(watch: TrafficWatch) -> LiveTrafficView:
    values = {it.name: getattr(watch, it.name) for it in fields(watch)}
    return LiveTrafficView(
        **values | {"budget": _money(watch.budget), "spent": _money(watch.spent)}
    )


@router.get("/lines/{line_id}/traffic", openapi_extra={"x-right": "look"})
def get_live_traffic(line_id: Id) -> LiveTrafficView:
    """Say whether people ask something else than before, and whether the answers got worse."""
    return _view(the_service().traffic(line_id))


@router.get("/lines/{line_id}/traffic/points", openapi_extra={"x-right": "look"})
def list_traffic_points(
    line_id: Id, kind: TrafficKind, version_id: Id | None = None, limit: Limit = 90
) -> list[TrafficPoint]:
    """List the results day by day, the newest first. Each one has its sample size."""
    return list(the_service().points(line_id, kind, version_id=version_id, limit=limit))


class LiveSampleRequest(ContractModel):
    """Which live answers are scored, and what that may cost."""

    is_on: bool
    rate: float = Field(ge=0, le=1)
    """The share of the requests that is drawn."""
    task_rates: dict[str, float] = Field(default_factory=dict, max_length=200)
    """Another share for single tasks."""
    most_a_day: int = Field(ge=1, le=MOST_A_DAY)
    budget: Money | None = None
    """For a month. Empty leaves the budget as it is."""


@router.put(
    "/lines/{line_id}/traffic/sample",
    openapi_extra={"x-right": "set_rules", "x-audit": ["monitoring.live_sample_changed"]},
)
def set_live_sample(line_id: Id, body: LiveSampleRequest) -> LiveTrafficView:
    """Turn the scoring of live answers on or off, and set its share and its budget."""
    service = the_service()
    budget = body.budget
    service.live_traffic.set_sample(
        line_id,
        LiveSampleSettings(**body.model_dump(exclude={"budget"})),
        None if budget is None else pricing.Money(budget.amount_micros, budget.currency),
        actor=_who(),
    )
    return _view(service.traffic(line_id))


class ExpectedChangeRequest(ContractModel):
    """A campaign or a season that changes what people ask."""

    kinds: list[InputKind] = Field(min_length=1)
    until: UtcDatetime
    reason: str = Field(min_length=1, max_length=2000)


@router.post(
    "/lines/{line_id}/traffic/expected",
    status_code=201,
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.change_expected"]},
)
def expect_change(line_id: Id, body: ExpectedChangeRequest) -> LiveTrafficView:
    """Say that a change in what people ask is expected until a day. It makes no alert then."""
    service = the_service()
    service.live_traffic.expect(line_id, body.kinds, body.until, body.reason, actor=_who())
    return _view(service.traffic(line_id))


@router.delete(
    "/lines/{line_id}/traffic/expected/{expected_id}",
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.expected_change_ended"]},
)
def end_expected_change(line_id: Id, expected_id: Id) -> LiveTrafficView:
    """End an expected change before its day."""
    service = the_service()
    service.live_traffic.end_expected(line_id, expected_id, actor=_who())
    return _view(service.traffic(line_id))


class NewStartRequest(ContractModel):
    kind: TrafficKind
    reason: str = Field(min_length=1, max_length=2000)


@router.post(
    "/lines/{line_id}/traffic/start",
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.comparison_restarted"]},
)
def start_comparison_anew(line_id: Id, body: NewStartRequest) -> LiveTrafficView:
    """Measure a new start from today on, because what is normal has changed for good."""
    service = the_service()
    service.live_traffic.start_anew(line_id, body.kind, body.reason, actor=_who())
    return _view(service.traffic(line_id))


# The way back (MON-6)


@router.get("/lines/{line_id}/step-back", openapi_extra={"x-right": "look"})
def get_step_back(line_id: Id) -> StepBackWatch:
    """Say whether the live versions clearly fail, what the app did, and who has to look."""
    return the_service().step_back(line_id)


class StepBackRulesRequest(ContractModel):
    """When the app steps back from a live version by itself."""

    is_on: bool
    off_reason: str | None = Field(default=None, max_length=2000)
    minutes: int
    fewest_requests: int
    most_errors: float
    """The share of failed requests that has to be clearly passed, from 0 to 1."""
    slowest_seconds: float | None
    """95 of 100 answers have to be faster. Empty: the time is not looked at."""
    quality_drop: float | None
    """So much smaller the share of good answers has to be. Empty: it is not looked at."""


@router.put(
    "/lines/{line_id}/step-back/rules",
    openapi_extra={"x-right": "set_rules", "x-audit": ["monitoring.step_back_rules_changed"]},
)
def set_step_back_rules(line_id: Id, body: StepBackRulesRequest) -> StepBackWatch:
    """Change when the app steps back by itself, or let it only give an alert."""
    service = the_service()
    service.step_backs.set_rules(line_id, StepBackRules(**body.model_dump()), actor=_who())
    return service.step_back(line_id)


class CloseStepBackRequest(ContractModel):
    reason: str = Field(min_length=1, max_length=2000)
    let_answer: bool = False
    """The version that is held back gets requests again."""


@router.post(
    "/step-backs/{step_back_id}/close",
    openapi_extra={"x-right": "approve", "x-audit": ["monitoring.step_back_closed"]},
)
def close_step_back(step_back_id: Id, body: CloseStepBackRequest) -> StepBack:
    """Say that you have looked at it. Only this ends the lock after a step back."""
    return the_service().step_backs.close(
        step_back_id, reason=body.reason, let_answer=body.let_answer, actor=_who()
    )

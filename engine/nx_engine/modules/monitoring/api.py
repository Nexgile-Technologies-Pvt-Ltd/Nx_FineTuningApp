"""Routes of `monitoring`. The app adds `/api/v1/monitoring` in front of each path."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.monitoring import (
    CheckEvery,
    LineWatch,
    LiveCheck,
    WatchAlert,
    WatchSchedule,
)
from nx_engine.core import registry as modules
from nx_engine.core.types import ContractModel, Id
from nx_engine.modules.monitoring.schedule import LONGEST_LIMIT, SHORTEST_LIMIT
from nx_engine.modules.monitoring.service import the_service

router = APIRouter()

Limit = Annotated[int, Query(ge=1, le=500)]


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
    return the_service().set_schedule(line_id, WatchSchedule(**body.model_dump()))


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
    return the_service().alert_book.close(alert_id, reason=body.reason)

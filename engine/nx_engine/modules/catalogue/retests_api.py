"""Routes for tests of live model lines against new base models."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path
from pydantic import Field

from nx_engine.contracts.catalogue import RunsHere
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.registry import Registry
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Money, UtcDatetime
from nx_engine.modules.catalogue.answers import the_service
from nx_engine.modules.catalogue.retests.plan import RetestNotPossibleError
from nx_engine.modules.catalogue.retests.records import (
    Retest,
    RetestCost,
    RetestEvery,
    RetestModel,
    RetestSchedule,
)

router = APIRouter(prefix="/retests")

type LineId = Annotated[str, Path(max_length=100)]
type TestId = Annotated[str, Path(max_length=100)]

NEEDS = ("registry", "evaluation", "training", "datasets")
"""Without one of them nothing can be tested."""


class RetestLineRow(ContractModel):
    """A model line with a live version."""

    line_id: str
    line_name: str
    project_id: str
    project_name: str
    live_version_name: str
    live_model_name: str
    newest: Retest | None = Field(description="The newest test, open or ended.")
    every: RetestEvery | None
    next_at: UtcDatetime | None


class RetestLines(ContractModel):
    items: list[RetestLineRow]
    without_live: int = Field(description="Model lines that have no live version yet.")
    missing: list[str] = Field(description="Parts of the app that a test needs and that are off.")


class RetestOffer(ContractModel):
    """A new base model that this line may use."""

    model_id: str
    name: str
    publisher: str | None
    parameters: int | None
    runs_here: RunsHere
    reason: str
    is_here: bool = Field(description="Its files are on this computer.")
    was_tested: bool = Field(description="Against the version that is live now.")


class RetestLinePage(ContractModel):
    line_id: str
    line_name: str
    project_id: str
    project_name: str
    problem: str | None = Field(description="Why this line cannot be tested now.")
    next_step: str | None
    live_version_name: str | None
    live_model_name: str | None
    test_set_name: str | None
    test_set_version: int | None
    cases: int = Field(description="Of the test set, with the hidden ones.")
    offers: list[RetestOffer]
    left_out: int = Field(description="Models whose terms, or a rule, do not allow this use.")
    tests: list[Retest] = Field(description="The newest first.")
    schedule: RetestSchedule


class RetestPlanIn(ContractModel):
    model_ids: list[str] = Field(max_length=50)
    tune: bool = False


class RetestPlanOut(ContractModel):
    """What a test would do and cost. Nothing has started."""

    models: list[RetestModel]
    cost: RetestCost


class RetestStartIn(RetestPlanIn):
    seen_cost: Money | None = Field(
        default=None, description="The highest cost on the screen. Null when nobody knows it."
    )


class RetestYesIn(ContractModel):
    seen_cost: Money | None = None


class RetestScheduleIn(ContractModel):
    every: RetestEvery | None = None
    starts_alone: bool = False
    tune: bool = False
    most_cost: Money | None = None


@router.get("/lines", openapi_extra={"x-right": "look"})
def list_retest_lines() -> RetestLines:
    """Return every model line with a live version, and what the last test of new models said."""
    projects = registry.get(Projects)
    active = registry.current()
    missing = [name for name in NEEDS if active.source(name) == "unavailable"]
    if missing:
        return RetestLines(items=[], without_live=0, missing=missing)
    retests, versions = the_service().retests, registry.get(Registry)
    rows, without = [], 0
    for project in projects.list_projects():
        for line in projects.list_lines(project.id):
            live = versions.live(line.id)
            if live is None:
                without += 1
                continue
            schedule = retests.schedule(line.id)
            rows.append(
                RetestLineRow(
                    line_id=line.id,
                    line_name=line.name,
                    project_id=project.id,
                    project_name=project.name,
                    live_version_name=live.name,
                    live_model_name=retests.planner.name_of(live.base.model_id),
                    newest=next(iter(retests.of_line(line.id)), None),
                    every=schedule.every,
                    next_at=schedule.next_at,
                )
            )
    return RetestLines(items=rows, without_live=without, missing=[])


@router.get("/lines/{line_id}", openapi_extra={"x-right": "look"})
def get_retest_line(line_id: LineId) -> RetestLinePage:
    """Return what can be tested for one model line, its schedule and every earlier test."""
    return _page(registry.get(Projects).get_line(line_id))


@router.post(
    "/lines/{line_id}/plan",
    openapi_extra={"x-right": "look", "x-audit": "Changes nothing. It only estimates."},
)
def plan_retest(line_id: LineId, body: RetestPlanIn) -> RetestPlanOut:
    """Estimate a test before it starts. This changes nothing and sends nothing."""
    plan = the_service().retests.plan(line_id, body.model_ids, tune=body.tune)
    return RetestPlanOut(models=plan.models, cost=plan.cost)


@router.post(
    "/lines/{line_id}/tests",
    status_code=201,
    openapi_extra={"x-right": "build", "x-audit": ["catalogue.retest_started"]},
)
def start_retest(line_id: LineId, body: RetestStartIn) -> Retest:
    """Test new base models against the live version. Nothing goes live from here."""
    return the_service().retests.start(line_id, body.model_ids, tune=body.tune, seen=body.seen_cost)


@router.put(
    "/lines/{line_id}/schedule",
    openapi_extra={"x-right": "build", "x-audit": ["catalogue.retest_schedule_changed"]},
)
def set_retest_schedule(line_id: LineId, body: RetestScheduleIn) -> RetestSchedule:
    """Look for new models each month or each quarter. The app asks before a test starts, unless a
    limit for the cost lets it start alone."""
    wanted = RetestSchedule(**body.model_dump(exclude={"most_cost"}), most_cost=body.most_cost)
    return the_service().retests.set_schedule(line_id, wanted)


@router.post(
    "/tests/{test_id}/start",
    openapi_extra={"x-right": "build", "x-audit": ["catalogue.retest_started"]},
)
def say_yes_to_retest(test_id: TestId, body: RetestYesIn) -> Retest:
    """Let a test start that the schedule asked for."""
    return the_service().retests.say_yes(test_id, seen=body.seen_cost)


@router.post(
    "/tests/{test_id}/cancel",
    openapi_extra={"x-right": "build", "x-audit": ["catalogue.retest_ended"]},
)
def cancel_retest(test_id: TestId) -> Retest:
    """Stop a test, with its downloads, test runs and trainings. Or say no to a proposed one."""
    return the_service().retests.cancel(test_id)


def _page(line: ModelLine) -> RetestLinePage:
    service = the_service()
    retests = service.retests
    tests = retests.of_line(line.id)
    page = RetestLinePage(
        line_id=line.id,
        line_name=line.name,
        project_id=line.project_id,
        project_name=registry.get(Projects).get(line.project_id).name,
        problem=None,
        next_step=None,
        live_version_name=None,
        live_model_name=None,
        test_set_name=None,
        test_set_version=None,
        cases=0,
        offers=[],
        left_out=0,
        tests=tests,
        schedule=retests.schedule(line.id),
    )
    try:
        subject = retests.planner.subject(line.id)
    except RetestNotPossibleError as error:
        return page.model_copy(update={"problem": error.detail, "next_step": error.next_step})
    offered, left_out = retests.planner.offered(subject)
    tested = {
        model.model_id
        for test in tests
        if test.live_version_id == subject.live.id
        for model in test.models
        if model.untuned or model.tuned
    }
    offers = []
    for entry in offered:
        here = service.runs_here(entry.id)
        offers.append(
            RetestOffer(
                model_id=entry.id,
                name=entry.name,
                publisher=entry.publisher.value,
                parameters=entry.parameters.value,
                runs_here=here.result,
                reason=here.reason,
                is_here=retests.planner.is_here(entry.id),
                was_tested=entry.id in tested,
            )
        )
    test_set = subject.test_set
    return page.model_copy(
        update={
            "live_version_name": subject.live.name,
            "live_model_name": retests.planner.name_of(subject.base_id),
            "test_set_name": test_set.name,
            "test_set_version": test_set.version,
            "cases": test_set.open_cases + test_set.blind_cases,
            "offers": offers,
            "left_out": left_out,
        }
    )

"""Routes for a search for good settings."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.training import RunState, load_run_file
from nx_engine.core import registry
from nx_engine.core.types import BigInt, ContractModel, Id, UtcDatetime

from .choices import Choices, Wish
from .rules import SettingValue
from .search import SearchChoices, SearchRange, SearchSetting, Spread, settings_to_search
from .searches import Searches, SearchPlan, SearchState, TrialNow
from .service import service

router = APIRouter(prefix="/searches")


class TrialView(ContractModel):
    run_id: Id
    number: int
    values: Mapping[str, SettingValue]
    """Field of the run file to its value, for the settings that are searched."""
    seed: int
    state: RunState
    weak: bool
    """The search ended it early, because it was behind the others."""
    code: str | None
    reason: str | None
    next_step: str | None
    loss: float | None
    """The validation loss of its best checkpoint, or the lowest one so far."""
    best_step: int | None
    steps: int
    total_steps: int | None
    used_seconds: int
    has_files: bool
    """False when its checkpoints were deleted to save space."""


class SearchView(ContractModel):
    """One search, for the list."""

    id: Id
    project_id: Id
    line_id: Id
    name: str
    model_id: str
    model_name: str
    state: RunState
    code: str | None
    reason: str | None
    """Why it is over, or what it waits for."""
    next_step: str | None
    trials: int
    """How many were started."""
    most_trials: int
    used_seconds: int
    limit_seconds: int
    """The working time of all trials together. It already takes the limit of money into
    account."""
    used_micros: BigInt | None
    """None when nobody knows the price."""
    limit_micros: BigInt | None
    """What the user entered. None when only the time is limited."""
    currency: str | None
    best_loss: float | None
    sample: bool
    created_at: UtcDatetime
    ended_at: UtcDatetime | None


class SearchDetail(SearchView):
    """The page of a search."""

    dataset_names: list[str]
    ranges: list[SearchRange]
    table: list[TrialView]
    """All trials, in the order in which they were started."""
    best_run_id: Id | None
    """The trial with the lowest validation loss. The launch screen can begin with its
    settings."""
    spread: Spread | None
    can_try_second_seed: bool


class NewSearch(Choices):
    choices: SearchChoices
    confirmed: Annotated[str, Field(min_length=1)]
    """The digest that the plan showed and the user confirmed."""


@router.post(
    "/settings",
    openapi_extra={"x-audit": "Changes nothing: it works out which settings can be searched."},
)
def list_search_settings(body: Wish) -> list[SearchSetting]:
    """List the settings that a search can change, with a range to begin with."""
    return settings_to_search(service().planner.recommend(body))


@router.post("/plan", openapi_extra={"x-audit": "Changes nothing: it shows what would happen."})
def make_search_plan(body: SearchChoices) -> SearchPlan:
    """Say what a search would do and cost. Nothing is started or saved."""
    return _searches().plan(body)


@router.post("", status_code=201, openapi_extra={"x-audit": ["training.search_started"]})
def create_search(body: NewSearch) -> SearchDetail:
    """Start the search that the user confirmed after the plan was shown."""
    searches = _searches()
    return _detail(searches.state(searches.start(body.choices, body.confirmed)))


@router.get("")
def list_searches(line_id: Id) -> list[SearchView]:
    """List the searches of a model line, newest first."""
    return [_view(state) for state in _searches().of_line(line_id)]


@router.get("/{search_id}")
def get_search(search_id: Id) -> SearchDetail:
    """Return one search with all its trials."""
    return _detail(_searches().state(search_id))


@router.post("/{search_id}/pause", openapi_extra={"x-audit": ["training.search_paused"]})
def pause_search(search_id: Id) -> SearchDetail:
    """Save the trial that runs, and start no other one."""
    _searches().pause(search_id)
    return get_search(search_id)


@router.post("/{search_id}/resume", openapi_extra={"x-audit": ["training.search_resumed"]})
def resume_search(search_id: Id) -> SearchDetail:
    """Go on where the search was paused."""
    _searches().resume(search_id)
    return get_search(search_id)


@router.post("/{search_id}/cancel", openapi_extra={"x-audit": ["training.search_ended"]})
def cancel_search(search_id: Id) -> SearchDetail:
    """Stop for good. The best trials so far keep their files."""
    _searches().cancel(search_id)
    return get_search(search_id)


@router.post("/{search_id}/second-seed", openapi_extra={"x-audit": ["training.search_second_seed"]})
def try_second_seed(search_id: Id) -> SearchDetail:
    """Try the best settings once more with another seed, inside the same budget."""
    _searches().try_second_seed(search_id)
    return get_search(search_id)


def _searches() -> Searches:
    return service().searches


def _dataset_names(state: SearchState) -> list[str]:
    names = []
    for stage in load_run_file(state.row.run_file).stages:
        try:
            version = registry.get(Datasets).get_version(stage.dataset.version_id)
        except DatasetsError:
            names.append(stage.dataset.version_id)
        else:
            names.append(f"{version.dataset_name}, version {version.number}")
    return names


def _view(state: SearchState) -> SearchView:
    row = state.row
    losses = {one.run.id: one.loss for one in state.trials}
    return SearchView(
        id=row.id,
        project_id=row.project_id,
        line_id=row.line_id,
        name=row.name,
        model_id=row.model_id,
        model_name=row.model_name,
        state=RunState(row.state),
        code=row.code,
        reason=row.reason,
        next_step=row.next_step,
        trials=len(state.trials),
        most_trials=row.most_trials,
        used_seconds=state.used_seconds,
        limit_seconds=row.limit_seconds,
        used_micros=state.used_micros,
        limit_micros=row.limit_micros,
        currency=row.currency,
        best_loss=losses.get(state.best_run_id) if state.best_run_id else None,
        sample=any(one.run.sample for one in state.trials),
        created_at=row.created_at,
        ended_at=row.ended_at,
    )


def _detail(state: SearchState) -> SearchDetail:
    return SearchDetail(
        **_view(state).model_dump(),
        dataset_names=_dataset_names(state),
        ranges=[SearchRange.model_validate(one) for one in state.row.ranges],
        table=[_trial(one) for one in state.trials],
        best_run_id=state.best_run_id,
        spread=state.spread,
        can_try_second_seed=state.room_for_second_seed,
    )


def _trial(now: TrialNow) -> TrialView:
    trial, run = now.trial, now.run
    return TrialView(
        run_id=run.id,
        number=trial.number,
        values=trial.values,
        seed=trial.seed,
        state=RunState(run.state),
        weak=trial.weak,
        code=run.code,
        reason=run.reason,
        next_step=run.next_step,
        loss=now.loss,
        best_step=now.best_step,
        steps=now.steps,
        total_steps=now.total_steps,
        used_seconds=now.used_seconds,
        has_files=trial.has_files,
    )

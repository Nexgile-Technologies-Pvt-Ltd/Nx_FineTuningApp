"""Routes of `training`. The app adds `/api/v1/training` in front of each path."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse
from pydantic import Field

from nx_engine.contracts.compute import Compute, Override
from nx_engine.contracts.datasets import Datasets, DatasetsError, DatasetVersion, RowKind, Split
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import LOCAL_USER
from nx_engine.contracts.training import (
    Adapter,
    Checkpoints,
    Difference,
    Event,
    Method,
    Precision,
    ResultFile,
    RewardSample,
    Run,
    RunRecord,
    RunState,
    Settings,
    Validation,
    load_run_file,
)
from nx_engine.core import registry
from nx_engine.core.types import BigInt, ContractModel, Id, UtcDatetime

from . import api_graders, api_scripts, api_search, api_tools
from .apple import Limit, is_apple, limits_of
from .choices import Choices, LaunchChoices, Wish
from .compare import CandidateResult, common_cause, result_of
from .downloads import ModelLoading
from .forks import KeptCheckpoint
from .models import LaunchRow, RunRow
from .plan import LaunchPlan, PlanProblem, RunEstimate, WeightsChoice
from .rules import Recommendation
from .service import changes_of, service

router = APIRouter()
router.include_router(api_search.router)
router.include_router(api_scripts.router)
router.include_router(api_graders.router)
router.include_router(api_tools.router)

EVENTS_AT_ONCE = 5000


class RunView(ContractModel):
    """One run, for lists and for its page."""

    id: Id
    launch_id: Id | None
    search_id: Id | None
    """Set for a trial of a search. Only the search can pause, resume or cancel it."""
    project_id: Id
    line_id: Id
    name: str
    model_id: str
    model_name: str
    method_name: str
    """What is trained and how, such as "QLoRA + DPO". Answers (SFT) are not named, because most
    runs learn from them."""
    weights_bits: int
    dataset_version_ids: list[str]
    dataset_names: list[str]
    """With the number of the version. The ID, when the version is gone."""
    state: RunState
    code: str | None
    reason: str | None
    next_step: str | None
    parent_run_id: Id | None
    parent_step: int | None
    changes: Mapping[str, Any]
    """For a fork: field of the run file to its old and its new value."""
    repeats_run_id: Id | None
    has_result: bool
    has_adapter: bool
    """A part of it has ended, so another run can go on from its adapter."""
    start_from_run_id: str | None
    """The run whose adapter this one went on from."""
    loading: ModelLoading | None
    """Set while the base model is being downloaded, before the run starts."""
    server_step: str | None = None
    """What the app does for a run on a GPU server while the worker writes nothing yet, such as
    sending the model. While the line is down, it says why."""
    connected: bool = True
    """False while the line to the GPU server is down. The run goes on there."""
    expected_start: UtcDatetime | None = None
    """For a run that waits in the queue of the cluster: when it may begin. None when nobody can
    say. `reason` says why it waits."""
    interruptions: int = 0
    """How often another run of its business unit took its GPU in the cluster. It went on from
    its last checkpoint each time."""
    estimate: RunEstimate | None = None
    """As it was at the start. None when nobody could estimate it, and for older runs."""
    price_per_hour_micros: BigInt | None = None
    """What the ledger pays for one hour of this run, for all of its GPUs together, from the
    same price as its entries. None when the price book has none."""
    price_currency: str | None = None
    estimate_id: str | None = None
    verdict_id: str | None = None
    """Of the fit check that allowed the start, for VIS-8."""
    version_id: str | None = None
    """The model version that the registry made from this run, once there is one."""
    custom: bool = False
    """A custom training script trained it (TRN-16)."""
    script_name: str | None = None
    created_at: UtcDatetime
    started_at: UtcDatetime | None
    ended_at: UtcDatetime | None
    sample: bool


class LaunchLeftOut(ContractModel):
    """A candidate that was not started."""

    model_id: str
    model_name: str
    code: str
    reason: str


class LaunchView(ContractModel):
    id: Id
    project_id: Id
    line_id: Id
    name: str
    created_at: UtcDatetime
    left_out: list[LaunchLeftOut]
    runs: list[RunView]


class LaunchDetail(LaunchView):
    """The page that compares the candidates."""

    results: list[CandidateResult]
    common_cause: PlanProblem | None


type Unusuals = Annotated[list[str], Field(max_length=100)]
"""Fields of the run file, such as `adapter.rank`, whose value is outside its safe range and
that the user confirmed all the same."""


class NewLaunch(Choices):
    choices: LaunchChoices
    confirmed: Annotated[list[str], Field(min_length=1, max_length=5)]
    """The digests of the run files that the plan showed and the user confirmed."""
    confirmed_unusual: Unusuals = Field(default_factory=list)


class NewRunFromFile(Choices):
    project_id: Id
    line_id: Id
    run_file: str
    """The text of a run file, as YAML."""
    confirmed_unusual: Unusuals = Field(default_factory=list)


class EventList(ContractModel):
    state: RunState
    events: list[Event]
    """In the order in which they were written."""
    more: bool
    """True when there are more after these. Ask again with the last `seq`."""


class RunPart(ContractModel):
    method: Method
    dataset_version_id: str
    settings: Settings


class RunSettings(ContractModel):
    parts: list[RunPart]
    """In the order in which they run, for example answers and then preferences."""
    adapter: Adapter
    precision: Precision
    validation: Validation
    checkpoints: Checkpoints
    seed: int


class ForkOptions(ContractModel):
    """What a fork of this run can begin with, and the values that it can change."""

    checkpoints: list[KeptCheckpoint]
    stages: list[Settings]
    dropout: float
    validation: Validation


class NewFork(Choices):
    stage: Annotated[int, Field(ge=0, le=3)] = 0
    step: Annotated[int, Field(ge=1)]
    changes: dict[str, Any] = Field(default_factory=dict)
    """Fields as they are written in the run file, such as `stages[0].settings.epochs`, to their
    new values."""
    override_reason: Annotated[str, Field(min_length=3, max_length=300)] | None = None
    """Why the run should start although it probably does not fit on the GPU."""
    confirmed_unusual: Unusuals = Field(default_factory=list)


class Differences(ContractModel):
    """What is not the same as in the run that this one repeats."""

    repeats_run_id: Id | None
    known: bool
    """False until both runs have started."""
    differences: list[Difference]


class TargetView(ContractModel):
    id: str
    name: str
    gpus: list[str]
    uses_mlx: bool
    """True on Apple Silicon."""
    limits: list[Limit]
    """What does not work there, with the reason."""


class LineOption(ContractModel):
    id: Id
    name: str


class ModelOption(ContractModel):
    """A base model that can be a candidate."""

    id: str
    name: str
    parameters: BigInt | None
    weights: list[WeightsChoice]
    here: bool
    """False when it has to be downloaded first."""
    blocked_reason: str | None
    """Why it cannot be chosen, for example because of its licence."""
    mlx_reason: str | None
    """Why it cannot be chosen for a target that uses MLX."""


class DatasetOption(ContractModel):
    version_id: str
    name: str
    """The name of the dataset, with the number of the version."""
    kinds: list[RowKind]
    train_rows: int
    validation_rows: int
    blocked_reason: str | None


class AdapterToBegin(ContractModel):
    """The adapter of an earlier run that the new run goes on from."""

    run_id: Id
    run_name: str
    model_id: str
    """The only base model that it fits."""
    adapter_digest: str
    adapter: Adapter


class LaunchOptions(ContractModel):
    """What the launch screen starts with."""

    line_name: str
    models: list[ModelOption]
    suggested: list[str]
    """The candidates to begin with. Three, when there are that many."""
    datasets: list[DatasetOption]
    targets: list[TargetView]
    begin: AdapterToBegin | None = None
    """Set when the launch goes on from the adapter of an earlier run."""
    recommendation: Recommendation
    """For the first dataset that can be used, the suggested models and the first target."""


@router.get("/lines")
def list_lines(project_id: Id) -> list[LineOption]:
    """List the model lines of a project that can be trained."""
    return [
        LineOption(id=line.id, name=line.name)
        for line in registry.get(Projects).list_lines(project_id)
    ]


@router.get("/options")
def get_options(project_id: Id, line_id: Id, start_run_id: Id | None = None) -> LaunchOptions:
    """Return what can be chosen for a launch, and the settings to begin with. With
    `start_run_id`, the launch goes on from the adapter of that run and learns from
    preferences."""
    training = service()
    found = training.planner.options(project_id, line_id)
    start = training.newest_adapter(start_run_id) if start_run_id else None
    suggested = [start.result.base_model.id] if start else found.suggested
    # Without conversations or text, pairs alone can be enough.
    first = None if start else found.dataset_version_id
    return LaunchOptions(
        line_name=registry.get(Projects).get_line(line_id).name,
        models=[
            ModelOption(
                id=option.model.id,
                name=option.model.name,
                parameters=option.model.parameters.value,
                weights=option.weights,
                here=option.here,
                blocked_reason=option.blocked_reason,
                mlx_reason=option.mlx_reason,
            )
            for option in found.models
        ],
        suggested=suggested,
        datasets=[
            DatasetOption(
                version_id=version.id,
                name=_name_of(version),
                kinds=list(version.kinds),
                train_rows=version.rows_by_split.get(Split.TRAIN, 0),
                validation_rows=version.rows_by_split.get(Split.VALIDATION, 0),
                blocked_reason=reason,
            )
            for version, reason in found.datasets
        ],
        targets=[
            TargetView(
                id=target.id,
                name=target.name,
                gpus=[gpu.name for gpu in target.gpus],
                uses_mlx=is_apple(target),
                limits=list(limits_of(target)),
            )
            for target in registry.get(Compute).targets()
        ],
        begin=AdapterToBegin(
            run_id=start.run_id,
            run_name=start.run_name,
            model_id=start.result.base_model.id,
            adapter_digest=start.result.digest,
            adapter=start.adapter,
        )
        if start
        else None,
        recommendation=training.planner.recommend(
            Wish(
                project_id=project_id,
                line_id=line_id,
                dataset_version_id=first,
                preference_version_id=found.first_with(RowKind.PREFERENCE)
                if start or first is None
                else None,
                model_ids=suggested,
                start_from=start.start_from if start else None,
            )
        ),
    )


@router.post(
    "/recommendation",
    openapi_extra={"x-audit": "Changes nothing: it works out which settings fit."},
)
def recommend_settings(body: Wish) -> Recommendation:
    """Say which method and which settings fit this data, with the reason and the source of each.
    The same data always gives the same answer. Nothing is started or saved."""
    return service().planner.recommend(body)


@router.post("/plan")
def make_plan(body: LaunchChoices) -> LaunchPlan:
    """Say what would happen: estimate, order, time and budget. Nothing is started or saved."""
    return service().planner.plan(body)


@router.post("/launches", status_code=201)
def create_launch(body: NewLaunch) -> LaunchDetail:
    """Start the candidates that the user confirmed after the plan was shown."""
    launch_id, _ = service().launch_candidates(
        body.choices,
        body.confirmed,
        confirmed_unusual=body.confirmed_unusual,
        actor=LOCAL_USER.name,
    )
    return get_launch(launch_id)


@router.get("/launches")
def list_launches(line_id: Id) -> list[LaunchView]:
    """List what was started for a model line, newest first."""
    training = service()
    rows = training.rows(line_id=line_id)
    return [
        _launch_view(launch, [row for row in rows if row.launch_id == launch.id])
        for launch in training.launches(line_id)
    ]


@router.get("/launches/{launch_id}")
def get_launch(launch_id: Id) -> LaunchDetail:
    """Return the candidates of one launch side by side."""
    training = service()
    launch = training.launch_row(launch_id)
    rows = training.rows(launch_id=launch_id)
    view = _launch_view(launch, rows)
    runs = list(reversed(rows))
    return LaunchDetail(
        **view.model_dump(),
        results=[
            result_of(row.id, training.events(row.id), training.record(row.id)) for row in runs
        ],
        common_cause=common_cause(
            [(RunState(row.state), row.code, row.reason, row.next_step) for row in runs]
        ),
    )


@router.get("/runs")
def list_runs(line_id: Id) -> list[RunView]:
    """List the runs of a model line, newest first."""
    return [_run_view(row) for row in service().rows(line_id=line_id)]


@router.post("/runs/from-file", status_code=201)
def create_run_from_file(body: NewRunFromFile) -> RunView:
    """Start one run from the text of a run file."""
    training = service()
    run = training.launch_file(
        body.run_file,
        project_id=body.project_id,
        line_id=body.line_id,
        confirmed_unusual=body.confirmed_unusual,
    )
    return _view_of(run)


@router.get("/runs/{run_id}")
def get_run(run_id: Id) -> RunView:
    """Return one run in its present state."""
    return _view_of(service().get_run(run_id))


@router.get("/runs/{run_id}/events")
def list_events(
    run_id: Id, after: Annotated[int, Query(ge=0, description="The last `seq` you saw")] = 0
) -> EventList:
    """Return what the worker wrote after `after`."""
    training = service()
    state = training.get_run(run_id).state
    events = training.events(run_id, after_seq=after)
    return EventList(
        state=state, events=list(events[:EVENTS_AT_ONCE]), more=len(events) > EVENTS_AT_ONCE
    )


@router.get("/runs/{run_id}/samples", openapi_extra={"x-right": "read_content"})
def list_samples(run_id: Id) -> list[RewardSample]:
    """Reinforcement tuning: the newest answers of the model, with what the graders said."""
    return service().samples(run_id)


@router.get("/runs/{run_id}/file", response_class=PlainTextResponse)
def get_run_file(run_id: Id) -> str:
    """Return the run file as YAML. Start a run from it to repeat this one."""
    return service().run_file(run_id)


@router.get("/runs/{run_id}/settings")
def get_run_settings(run_id: Id) -> RunSettings:
    """Return the choices of this run, as they were when it started."""
    spec = load_run_file(service().run_file(run_id))
    return RunSettings(
        parts=[
            RunPart(
                method=stage.method,
                dataset_version_id=stage.dataset.version_id,
                settings=stage.settings,
            )
            for stage in spec.stages
        ],
        adapter=spec.adapter,
        precision=spec.precision,
        validation=spec.validation,
        checkpoints=spec.checkpoints,
        seed=spec.seed,
    )


@router.get("/runs/{run_id}/record")
def get_record(run_id: Id) -> RunRecord | None:
    """Return seed, versions, GPU hours and the rest of what is kept for a run. Empty until it
    has ended for the first time."""
    return service().record(run_id)


@router.get("/runs/{run_id}/differences")
def get_differences(run_id: Id) -> Differences:
    """Compare the software and the hardware with the run that this one repeats."""
    training = service()
    run = training.get_run(run_id)
    found = training.differences(run_id)
    return Differences(
        repeats_run_id=run.repeats_run_id,
        known=found is not None,
        differences=list(found[1]) if found else [],
    )


@router.get("/runs/{run_id}/files")
def list_result_files(run_id: Id) -> list[ResultFile]:
    """List the files of the result, with their digests."""
    return list(service().result_files(run_id))


@router.get("/runs/{run_id}/checkpoints")
def list_checkpoints(run_id: Id) -> ForkOptions:
    """List the checkpoints that are still there, and the settings that a fork can change."""
    training = service()
    spec = load_run_file(training.run_file(run_id))
    return ForkOptions(
        checkpoints=training.checkpoints(run_id),
        stages=[stage.settings for stage in spec.stages],
        dropout=spec.adapter.dropout,
        validation=spec.validation,
    )


@router.post(
    "/runs/{run_id}/fork",
    status_code=201,
    openapi_extra={"x-audit": ["training.run_started"]},
)
def fork_run(run_id: Id, body: NewFork) -> RunView:
    """Start a new run that goes on from a checkpoint of this one, with changed settings."""
    override = (
        Override(reason=body.override_reason, actor=LOCAL_USER.name)
        if body.override_reason
        else None
    )
    run = service().fork(
        run_id,
        stage=body.stage,
        step=body.step,
        changes=body.changes,
        override=override,
        confirmed_unusual=body.confirmed_unusual,
    )
    return _view_of(run)


@router.post("/runs/{run_id}/repeat", status_code=201)
def repeat_run(run_id: Id) -> RunView:
    """Start a run again from its own file."""
    return _view_of(service().repeat(run_id))


@router.post("/runs/{run_id}/pause")
def pause_run(run_id: Id) -> RunView:
    """Save a checkpoint and stop. The GPU is free after that."""
    return _view_of(service().pause(run_id))


@router.post("/runs/{run_id}/resume")
def resume_run(run_id: Id) -> RunView:
    """Go on from the last checkpoint."""
    return _view_of(service().resume(run_id))


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: Id) -> RunView:
    """Stop for good. The best checkpoint so far is kept."""
    return _view_of(service().cancel(run_id))


def _view_of(run: Run) -> RunView:
    return _run_view(service().row(run.id))


def _dataset_name(version_id: str) -> str:
    try:
        return _name_of(registry.get(Datasets).get_version(version_id))
    except DatasetsError:
        return version_id


def _name_of(version: DatasetVersion) -> str:
    return f"{version.dataset_name}, version {version.number}"


def _run_view(row: RunRow) -> RunView:
    spec = load_run_file(row.run_file)
    server = service().server_state(row)
    price = service().price_per_hour(row)
    others = [stage.method.short_name for stage in spec.stages if stage.method is not Method.SFT]
    methods = dict.fromkeys([spec.tuning_name, *others])
    return RunView(
        id=row.id,
        launch_id=row.launch_id,
        search_id=row.search_id,
        project_id=row.project_id,
        line_id=row.line_id,
        name=row.name,
        model_id=row.model_id,
        model_name=row.model_name,
        method_name=" + ".join(methods),
        weights_bits=spec.precision.weights_bits,
        dataset_version_ids=[stage.dataset.version_id for stage in spec.stages],
        dataset_names=[_dataset_name(stage.dataset.version_id) for stage in spec.stages],
        state=RunState(row.state),
        code=row.code,
        reason=row.reason,
        next_step=row.next_step,
        parent_run_id=row.parent_run_id,
        parent_step=row.parent_step,
        changes=changes_of(row),
        repeats_run_id=row.repeats_run_id,
        has_result=bool(row.result_files),
        has_adapter=service().has_adapter(row),
        start_from_run_id=spec.start_from.run_id if spec.start_from else None,
        loading=service().loading(row.id),
        server_step=server.step,
        connected=server.connected,
        expected_start=server.expected_start,
        interruptions=server.interruptions,
        estimate=RunEstimate.model_validate(row.estimate) if row.estimate else None,
        price_per_hour_micros=price.micros if price else None,
        price_currency=price.currency if price else None,
        estimate_id=row.estimate_id,
        verdict_id=row.verdict_id,
        version_id=service().version_of(row),
        custom=spec.script is not None,
        script_name=spec.script.name if spec.script else None,
        created_at=row.created_at,
        started_at=row.started_at,
        ended_at=row.ended_at,
        sample=row.sample,
    )


def _launch_view(launch: LaunchRow, rows: list[RunRow]) -> LaunchView:
    return LaunchView(
        id=launch.id,
        project_id=launch.project_id,
        line_id=launch.line_id,
        name=launch.name,
        created_at=launch.created_at,
        left_out=[LaunchLeftOut(**item) for item in launch.left_out],
        runs=[_run_view(row) for row in reversed(rows)],
    )

"""Routes for the cluster of the team server: the shares of the business units, and the queue."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.compute import ComputeRun, RunPriority, RunStateError
from nx_engine.contracts.security import Identity, Right
from nx_engine.contracts.training import Training
from nx_engine.core import registry
from nx_engine.core.types import ContractModel
from nx_engine.modules.compute.cluster.service import TARGET_ID, Overview, QueuedRun
from nx_engine.modules.compute.service import service

router = APIRouter()

NAMES = "names of runs and business units, and why a run waits"


class ClusterUnitShare(ContractModel):
    """What one business unit has of the GPUs."""

    unit: str
    gpus: int = Field(description="Its share, as an admin has set it.")
    now: int = Field(
        description="What counts at this moment. It differs from the share only while runs still "
        "use what was taken away from a unit."
    )
    in_use: int = Field(description="More than its share when it uses what others leave free.")
    waiting: int = Field(description="Runs in its queue.")


class ClusterRun(ContractModel):
    """One run in the queue, or at work."""

    run_id: str | None = Field(description="Empty for a run of a project that you may not see.")
    name: str | None = Field(description="Empty for a run of a project that you may not see.")
    unit: str
    priority: RunPriority
    created_at: datetime
    is_at_work: bool
    is_protected: bool = Field(
        description="It was interrupted three times, so no run of its unit interrupts it again."
    )
    interruptions: int
    place: int | None = Field(description="1 is the next one of its unit. Empty at work.")
    reason: str | None = Field(description="Why it waits.")
    next_step: str | None
    expected_start: datetime | None = Field(description="Empty when nobody can know it yet.")
    expected_end: datetime | None
    may_change: bool = Field(description="You may change its priority.")


class ClusterSoftware(ContractModel):
    """The training software. The app has it once, and sends a copy to each run."""

    version: str
    size_bytes: int
    missing_bytes: int = Field(description="0 when all of it is here.")
    hosts: list[str] = Field(
        description="Where the rest comes from. Empty when the installation has it in a file."
    )
    step: str | None = Field(description="What it does now, while it loads.")
    problem: str | None = Field(description="Why the last try failed.")
    next_step: str | None


class ClusterOverview(ContractModel):
    """The GPUs of the cluster: whose they are, and which runs use them."""

    gpus: int
    gpu_name: str | None
    in_use: int
    shared: int = Field(description="GPUs that belong to no unit. Everybody can use them.")
    shares: list[ClusterUnitShare] = Field(description="By the name of the unit.")
    runs: list[ClusterRun] = Field(
        description="Those at work first, then those that wait, in the order of the queue."
    )
    note: str | None = Field(description="Something that an admin should know.")
    software: ClusterSoftware | None = Field(
        description="Empty when the app has none for these GPUs."
    )


class ClusterState(ContractModel):
    """The cluster, or why it cannot be shown."""

    is_set_up: bool = Field(description="False on a computer or a server without a cluster.")
    overview: ClusterOverview | None
    problem: str | None
    next_step: str | None


class NewClusterShare(ContractModel):
    """The new share of a business unit."""

    unit: Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
    gpus: Annotated[int, Field(ge=0, le=100_000)]


class NewRunPriority(ContractModel):
    """How urgent a run is among the runs of its own unit."""

    priority: RunPriority


@router.get("/cluster", openapi_extra={"x-right": "look", "x-no-training-content": NAMES})
def get_cluster() -> ClusterState:
    """Return the shares, the runs at work and the queue. Runs of projects that you may not see
    are there without their names."""
    target = next((t for t in service().cluster.targets()), None)
    if target is None:
        return ClusterState(is_set_up=False, overview=None, problem=None, next_step=None)
    if target.problem is not None:
        return ClusterState(
            is_set_up=True, overview=None, problem=target.problem, next_step=target.next_step
        )
    return ClusterState(
        is_set_up=True,
        overview=_shown(service().cluster.require().overview()),
        problem=None,
        next_step=None,
    )


@router.put(
    "/cluster/shares",
    openapi_extra={
        "x-right": "manage everywhere",
        "x-audit": ["compute.cluster_share_changed"],
        "x-no-training-content": NAMES,
    },
)
def set_cluster_share(body: NewClusterShare) -> ClusterOverview:
    """Give a business unit this many GPUs. Runs that work now go on to their end, also when
    the share becomes smaller than what they use."""
    cluster = service().cluster.require()
    cluster.give(body.unit, body.gpus)
    return _shown(cluster.overview())


@router.post(
    "/cluster/software",
    openapi_extra={
        "x-right": "manage everywhere",
        "x-audit": ["compute.cluster_software_loaded"],
        "x-no-training-content": NAMES,
    },
)
def load_cluster_software() -> ClusterOverview:
    """Allow the addresses that the training software comes from, and load it in the
    background. The first run needs it."""
    cluster = service().cluster.require()
    cluster.load_software()
    return _shown(cluster.overview())


@router.put(
    "/cluster/runs/{run_id}/priority",
    openapi_extra={
        "x-right": "build",
        "x-audit": ["compute.run_priority_changed"],
        "x-no-training-content": NAMES,
    },
)
def set_run_priority(run_id: str, body: NewRunPriority) -> ComputeRun:
    """Change how urgent a run is. An urgent run interrupts a less urgent one of the same unit
    when the unit has no GPU left. The other run goes on later from its checkpoint."""
    # Only somebody who may build in the project of the run finds it here.
    registry.get(Training).get_run(run_id)
    if service().get_run(run_id).target_id != TARGET_ID:
        raise RunStateError("Only runs in the cluster have a priority.")
    return service().set_priority(run_id, body.priority)


def _shown(overview: Overview) -> ClusterOverview:
    return ClusterOverview(
        gpus=overview.gpus,
        gpu_name=overview.gpu_name,
        in_use=overview.in_use,
        shared=overview.shared,
        shares=[
            ClusterUnitShare(
                unit=share.unit,
                gpus=share.gpus,
                now=share.now,
                in_use=share.in_use,
                waiting=share.waiting,
            )
            for share in overview.shares
        ],
        runs=[_run(run) for run in overview.runs],
        note=overview.note,
        software=ClusterSoftware.model_validate(asdict(overview.software))
        if overview.software
        else None,
    )


def _run(run: QueuedRun) -> ClusterRun:
    identity = registry.get(Identity)
    can_look = identity.can(Right.LOOK, run.project_id)
    return ClusterRun(
        run_id=run.run_id if can_look else None,
        name=run.name if can_look else None,
        unit=run.unit,
        priority=run.priority,
        created_at=run.created_at,
        is_at_work=run.is_at_work,
        is_protected=run.is_protected,
        interruptions=run.interruptions,
        place=run.place,
        # The words can name other runs of the same project.
        reason=run.reason if can_look else None,
        next_step=run.next_step if can_look else None,
        expected_start=run.expected_start,
        expected_end=run.expected_end,
        may_change=can_look and identity.can(Right.BUILD, run.project_id),
    )

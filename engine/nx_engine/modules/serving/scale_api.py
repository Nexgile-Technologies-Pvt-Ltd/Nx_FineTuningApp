"""Routes for the number of servers of a model line. `api.py` includes them."""

from __future__ import annotations

from typing import Self

from fastapi import APIRouter
from pydantic import Field, model_validator

from nx_engine.contracts.compute import Compute, ComputeError
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.serving import EndpointState
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.serving.copies import BlockedBy
from nx_engine.modules.serving.scale_rules import LONGEST, SHORTEST, ScalingSettings
from nx_engine.modules.serving.scaling import MOST, p95
from nx_engine.modules.serving.service import service

router = APIRouter()


class Limits(ContractModel):
    """Between these numbers, the app chooses by itself."""

    least: int = Field(1, ge=1, le=MOST, description="A live model never goes to zero.")
    most: int = Field(1, ge=1, le=MOST, description="Each server needs a GPU of its own.")
    limit_ms: int | None = Field(
        None,
        ge=SHORTEST,
        le=LONGEST,
        description="95 of 100 questions should have their first word after this time. One that "
        "waits longer for a free place goes to the next model of the routing rule.",
    )

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.least > self.most:
            raise ValueError("The smallest number of servers is larger than the largest one.")
        return self


class LineServer(ContractModel):
    """One server of the live model."""

    gpu: str | None = Field(None, description="Null: it runs on the processor.")
    is_ready: bool
    since: UtcDatetime | None = None


class ScalingBlocked(ContractModel):
    """Why there is no further server, although one is needed."""

    by: BlockedBy
    reason: str
    next_step: str


class LineScaling(ContractModel):
    line_id: Id
    line_name: str
    limits: Limits
    changed_at: UtcDatetime | None = None
    changed_by: str | None = None
    is_live: bool
    servers: list[LineServer] = Field(description="Those that answer, and one that is loading.")
    places: int = Field(description="So many questions can be answered at once.")
    running: int
    waiting: int = Field(description="Questions of real users that wait for a free place.")
    p95_ms: float | None = Field(
        None, description="Of the time to the first word in the last minute. Null: no questions."
    )
    answers: int = Field(description="Questions of the last minute behind `p95_ms`.")
    blocked: ScalingBlocked | None = None
    gpus: int | None = Field(None, description="GPUs of this computer. Null: nobody knows.")


@router.get("/lines/{line_id}/scaling", openapi_extra={"x-right": "look"})
def get_scaling(line_id: Id) -> LineScaling:
    """Return how many servers answer for a model line, how full they are, and its limits."""
    line = registry.get(Projects).get_line(line_id)
    serving = service()
    settings = serving.scale_rules.get(line_id)
    route = serving.route(line_id)
    found = serving.copies_of(route.endpoint.id) if route else None
    servers: list[LineServer] = []
    if route and found:
        first, copies = found
        is_ready = route.endpoint.state is EndpointState.READY
        servers = [
            LineServer(
                gpu=first.name if first else None, is_ready=is_ready, since=route.endpoint.ready_at
            ),
            *(
                LineServer(gpu=copy.gpu.name, is_ready=copy.is_ready, since=copy.asked_at)
                for copy in (*copies.ready, copies.loading)
                if copy
            ),
        ]
    signals = found[1].signals if found else None
    slowest = p95(signals.first_words) if signals else None
    blocked = found[1].blocked if found else None
    return LineScaling(
        line_id=line_id,
        line_name=line.name,
        limits=Limits(least=settings.least, most=settings.most, limit_ms=settings.limit_ms),
        changed_at=settings.changed_at,
        changed_by=settings.changed_by,
        is_live=route is not None,
        servers=servers,
        places=signals.slots if signals else 0,
        running=signals.running if signals else 0,
        waiting=signals.waiting if signals else 0,
        p95_ms=slowest * 1000 if slowest is not None else None,
        answers=len(signals.first_words) if signals else 0,
        blocked=ScalingBlocked(by=blocked.by, reason=blocked.reason, next_step=blocked.next_step)
        if blocked
        else None,
        gpus=_gpus(),
    )


@router.put(
    "/lines/{line_id}/scaling",
    openapi_extra={"x-right": "approve", "x-audit": ["serving.scaling_changed"]},
)
def change_scaling(line_id: Id, body: Limits) -> LineScaling:
    """Set between how many servers the app may choose, and the limit for the first word."""
    service().scale_rules.save(
        line_id, ScalingSettings(least=body.least, most=body.most, limit_ms=body.limit_ms)
    )
    return get_scaling(line_id)


def _gpus() -> int | None:
    try:
        report = registry.get(Compute).probe()
    except ComputeError:
        return None
    return sum(gpu.can_serve for gpu in report.machine.gpus)

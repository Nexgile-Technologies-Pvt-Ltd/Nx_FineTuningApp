"""Routes for the speed, the errors and the use of live versions. `api.py` includes them."""

from __future__ import annotations

from datetime import timedelta
from functools import cache
from typing import Annotated, Self

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.router import Router, RouterNotFoundError
from nx_engine.contracts.serving import Percentiles, ServingError, ServingStats
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime, utc_now
from nx_engine.modules.serving.figures import HERE, KEPT
from nx_engine.modules.serving.line_api import NameOf, version_names
from nx_engine.modules.serving.outside.service import OutsideState
from nx_engine.modules.serving.service import service

router = APIRouter()


class PeriodError(ServingError):
    code = "serving.period"
    status = 400
    next_step = "Choose a start that is before the end."


class Speed(ContractModel):
    """Measured by the gateway for each complete answer. Errors and cancelled requests are not
    in here."""

    p50_ms: float
    p95_ms: float = Field(description="With fewer than 20 requests, this is the slowest one.")
    requests: int = Field(description="How many were measured.")

    @classmethod
    def of(cls, found: Percentiles | None) -> Self | None:
        if found is None:
            return None
        return cls(p50_ms=found.p50_ms, p95_ms=found.p95_ms, requests=found.requests)


class AgentRequests(ContractModel):
    agent_id: str | None = None
    name: str
    requests: int
    errors: int
    cancelled: int


class VersionFigures(ContractModel):
    version_id: str
    name: str
    is_live: bool
    requests: int = Field(description="All of them, also errors, cancelled and refused ones.")
    errors: int
    cancelled: int = Field(description="The caller hung up. These are not errors.")
    refused: int = Field(
        description="The request was wrong or too long, or a guardrail stopped it. "
        "These are not errors of the version."
    )
    first_token: Speed | None = Field(
        None, description="Until the first word. Only for answers that come word by word."
    )
    total: Speed | None = Field(None, description="Until the end of the answer.")
    guardrails_first: Speed | None = Field(
        None, description="The part of `first_token` that the guardrails added."
    )
    guardrails_total: Speed | None = Field(
        None, description="The part of `total` that the guardrails added."
    )
    requests_per_minute: float
    output_tokens_per_second: float | None = Field(
        None, description="All tokens that were written, over the whole period."
    )
    gpu_use_percent: float | None = Field(
        None, description="With all programs on that GPU. Null means not available."
    )
    agents: list[AgentRequests]

    @classmethod
    def of(cls, stats: ServingStats, *, is_live: bool, name_of: NameOf, agent_of: NameOf) -> Self:
        return cls(
            version_id=stats.version_id,
            name=name_of(stats.version_id),
            is_live=is_live,
            requests=stats.requests,
            errors=stats.errors,
            cancelled=stats.cancelled,
            refused=stats.refused,
            first_token=Speed.of(stats.first_token),
            total=Speed.of(stats.total),
            guardrails_first=Speed.of(stats.guardrails_first),
            guardrails_total=Speed.of(stats.guardrails_total),
            requests_per_minute=stats.requests_per_minute,
            output_tokens_per_second=stats.output_tokens_per_second,
            gpu_use_percent=stats.gpu_use_percent,
            agents=[
                AgentRequests(
                    agent_id=use.agent,
                    name=agent_of(use.agent) if use.agent else "Unknown agent",
                    requests=use.requests,
                    errors=use.errors,
                    cancelled=use.cancelled,
                )
                for use in stats.agents
            ],
        )


class CopyFigures(VersionFigures):
    """The questions that a copy at another place answered. They are not in the row of its
    version, because it is another computer."""

    copy_id: str
    place_name: str
    region: str


class LineFigures(ContractModel):
    """One row for each version that had requests, and for the live one."""

    line_id: Id
    since: UtcDatetime
    until: UtcDatetime
    kept_days: int = Field(KEPT.days, description="Older figures are removed.")
    versions: list[VersionFigures]
    copies: list[CopyFigures] = Field(
        description="Each copy that had requests, and each one that can answer."
    )


@router.get("/lines/{line_id}/figures", openapi_extra={"x-right": "look"})
def get_line_figures(
    line_id: Id,
    since: Annotated[UtcDatetime | None, Query(description="Included. A day ago if empty.")] = None,
    until: Annotated[UtcDatetime | None, Query(description="Not included. Now if empty.")] = None,
) -> LineFigures:
    """Return speed, errors, throughput, GPU use and the calling agents for each version of a
    model line. p50 and p95 come from the raw values of the period."""
    until = until or utc_now()
    since = since or until - timedelta(days=1)
    if since >= until:
        raise PeriodError("The start of the period is not before its end.")
    registry.get(Projects).get_line(line_id)  # Says so when there is no such line.
    figures, live = service().figures, service().lines.live_version(line_id)
    found = figures.versions(line_id, since, until)
    if live is not None:
        found = [live, *(version_id for version_id in found if version_id != live)]
    copies = service().outside.rows(line_id)
    asked = figures.copies((it.version_id for it in copies), since, until)
    name_of, agent_of = version_names(), _agent_names()

    def figures_of(version_id: str, by: str) -> VersionFigures:
        return VersionFigures.of(
            service().stats(version_id, since, until, by=by),
            is_live=by == HERE and version_id == live,
            name_of=name_of,
            agent_of=agent_of,
        )

    return LineFigures(
        line_id=line_id,
        since=since,
        until=until,
        versions=[figures_of(version_id, HERE) for version_id in found],
        copies=[
            CopyFigures(
                **figures_of(it.version_id, it.id).model_dump(),
                copy_id=it.id,
                place_name=it.place_name,
                region=it.region,
            )
            for it in copies
            if it.id in asked or it.state == OutsideState.READY
        ],
    )


def _agent_names() -> NameOf:
    @cache
    def name_of(agent_id: str) -> str:
        try:
            return registry.get(Router).get_agent(agent_id).name
        except RouterNotFoundError:
            return "A deleted agent"

    return name_of

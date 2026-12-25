"""Routes for the live version of each model line. `api.py` includes them."""

from __future__ import annotations

from collections.abc import Callable
from functools import cache
from typing import Self

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.projects import ModelLine, Project, Projects
from nx_engine.contracts.registry import Registry, RegistryError, Version, VersionStatus
from nx_engine.contracts.serving import EndpointState, Switch, SwitchState
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.serving.service import service

router = APIRouter()

type NameOf = Callable[[str], str]


class VersionSwitch(ContractModel):
    """One change of the version that answers real users."""

    id: Id
    from_version_id: str | None = None
    from_name: str | None = None
    to_version_id: str
    to_name: str
    is_rollback: bool
    state: SwitchState = Field(
        description="`needs_consent`: nothing has changed. Ask again with `allow_break`."
    )
    had_break: bool
    reason: str | None = None
    next_step: str | None = None
    started_at: UtcDatetime
    ended_at: UtcDatetime | None = None

    @classmethod
    def of(cls, switch: Switch, name_of: NameOf) -> Self:
        return cls(
            id=switch.id,
            from_version_id=switch.from_version_id,
            from_name=name_of(switch.from_version_id) if switch.from_version_id else None,
            to_version_id=switch.to_version_id,
            to_name=name_of(switch.to_version_id),
            is_rollback=switch.is_rollback,
            state=switch.state,
            had_break=switch.had_break,
            reason=switch.reason,
            next_step=switch.next_step,
            started_at=switch.started_at,
            ended_at=switch.ended_at,
        )


class LiveVersion(ContractModel):
    """The version that answers real users of a line."""

    version_id: str
    name: str
    state: EndpointState = Field(description="`failed`: it should answer, but it does not run.")
    step: str | None = None
    since: UtcDatetime | None = None
    server_id: str | None = None
    precision: str | None = None
    unlike_tests: str | None = Field(
        None,
        description="What is not as in its tests, such as another device or files that were made "
        "again. Empty when nothing is.",
    )
    reason: str | None = None
    next_step: str | None = None


class WayBack(ContractModel):
    """Where a rollback leads."""

    version_id: str
    name: str
    ready_until: UtcDatetime | None = Field(
        None, description="Until then it is still loaded, and a rollback takes a moment."
    )


class LiveLine(ContractModel):
    """What answers the real users of one model line."""

    line_id: Id
    line_name: str
    project_id: Id
    project_name: str
    live: LiveVersion | None = None
    way_back: WayBack | None = None
    last_switch: VersionSwitch | None = Field(None, description="Also one that is running now.")


class LiveLineList(ContractModel):
    items: list[LiveLine]


class SwitchChoice(ContractModel):
    """A version that a person can switch to, or the reason why not."""

    version_id: str
    name: str
    status: VersionStatus
    is_live: bool
    blocked_reason: str | None = None
    next_step: str | None = None


class LiveLineDetail(LiveLine):
    choices: list[SwitchChoice] = Field(description="Newest first, at most 50.")
    switches: list[VersionSwitch] = Field(description="Newest first, at most 20.")


class NewSwitch(ContractModel):
    version_id: str = Field(max_length=100)
    allow_break: bool = Field(
        False, description="Stop the old version first when both do not fit into memory."
    )
    reason: str | None = Field(None, max_length=300)


class LineChange(ContractModel):
    reason: str | None = Field(None, max_length=300)


@router.get("/lines", openapi_extra={"x-right": "look"})
def list_live_lines(project_id: Id | None = None) -> LiveLineList:
    """List the model lines with the version that answers their real users."""
    projects = registry.get(Projects)
    wanted = [projects.get(project_id)] if project_id else projects.list_projects()
    name_of = version_names()
    return LiveLineList(
        items=[
            _line(line, project, name_of)
            for project in wanted
            for line in projects.list_lines(project.id)
        ]
    )


@router.get("/lines/{line_id}", openapi_extra={"x-right": "look"})
def get_live_line(line_id: Id) -> LiveLineDetail:
    """Return one model line with the versions that it can switch to, and its last switches."""
    name_of = version_names()
    versions, projects = registry.get(Registry), registry.get(Projects)
    line = projects.get_line(line_id)
    live = service().lines.live_version(line_id)
    found = versions.list_versions(
        line_id, statuses=[s for s in VersionStatus if s is not VersionStatus.RETIRED], limit=50
    )
    return LiveLineDetail(
        **_line(line, projects.get(line.project_id), name_of).model_dump(),
        choices=[_choice(version, live) for version in found.items],
        switches=[VersionSwitch.of(s, name_of) for s in service().lines.switches(line_id)],
    )


@router.post(
    "/lines/{line_id}/switch",
    status_code=202,
    openapi_extra={"x-right": "approve", "x-audit": ["serving.switched", "serving.rolled_back"]},
)
def switch_version(line_id: Id, body: NewSwitch) -> VersionSwitch:
    """Move a line to another version. The new one starts beside the old one, and gets the
    traffic only after it has answered a question."""
    asked = service().switch(
        line_id, body.version_id, allow_break=body.allow_break, reason=body.reason
    )
    return VersionSwitch.of(asked, version_names())


@router.post(
    "/lines/{line_id}/rollback",
    status_code=202,
    openapi_extra={"x-right": "approve", "x-audit": ["serving.rolled_back"]},
)
def roll_back(line_id: Id, body: LineChange) -> VersionSwitch:
    """Go back to the version before this one."""
    return VersionSwitch.of(service().rollback(line_id, reason=body.reason), version_names())


@router.post(
    "/lines/{line_id}/take-down",
    status_code=204,
    openapi_extra={"x-right": "approve", "x-audit": ["serving.line_taken_down"]},
)
def take_down(line_id: Id, body: LineChange) -> None:
    """Answer the real users of a line no longer, and free the memory."""
    service().take_down(line_id, reason=body.reason)


@router.get("/switches/{switch_id}", openapi_extra={"x-right": "look"})
def get_switch(switch_id: Id) -> VersionSwitch:
    """Return one switch. Ask again until it has ended."""
    return VersionSwitch.of(service().get_switch(switch_id), version_names())


def version_names() -> NameOf:
    versions = registry.get(Registry)

    @cache
    def name_of(version_id: str) -> str:
        try:
            return versions.get(version_id).name
        except RegistryError:
            return "A deleted version"

    return name_of


def _line(line: ModelLine, project: Project, name_of: NameOf) -> LiveLine:
    lines = service().lines
    route = lines.route(line.id)
    version_id = lines.live_version(line.id)
    live = None
    if version_id is not None:
        endpoint = route.endpoint if route else None
        problem = lines.problem(line.id)
        live = LiveVersion(
            version_id=version_id,
            name=name_of(version_id),
            state=endpoint.state if endpoint else EndpointState.FAILED,
            step=endpoint.step if endpoint else None,
            since=route.changed_at if route else None,
            server_id=endpoint.id if endpoint else None,
            precision=endpoint.precision if endpoint else None,
            unlike_tests=service().unlike_tests(endpoint.id) if endpoint else None,
            reason=endpoint.reason if endpoint else problem.detail if problem else None,
            next_step=endpoint.next_step if endpoint else problem.next_step if problem else None,
        )
    back = lines.way_back(line.id)
    is_ready = back and route and route.previous_version_id == back.id
    last = lines.switches(line.id, limit=1)
    running = lines.running_switch(line.id)
    shown = running or (last[0] if last else None)
    return LiveLine(
        line_id=line.id,
        line_name=line.name,
        project_id=project.id,
        project_name=project.name,
        live=live,
        way_back=WayBack(
            version_id=back.id,
            name=back.name,
            ready_until=route.previous_ready_until if route and is_ready else None,
        )
        if back
        else None,
        last_switch=VersionSwitch.of(shown, name_of) if shown else None,
    )


def _choice(version: Version, live: str | None) -> SwitchChoice:
    check = registry.get(Registry).can_serve(version.id)
    return SwitchChoice(
        version_id=version.id,
        name=version.name,
        status=version.status,
        is_live=version.id == live,
        blocked_reason=None if check.allowed else " ".join(check.reasons),
        next_step=None if check.allowed else check.next_step,
    )

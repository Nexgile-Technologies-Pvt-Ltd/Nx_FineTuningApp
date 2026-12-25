"""Routes of `router`. The app adds `/api/v1/router` in front of each path."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import Field

from nx_engine.contracts.router import (
    Agent,
    GatewayStatus,
    ModelKind,
    Target,
    TargetSpec,
)
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.router.agents import AgentValues, KeyInfo
from nx_engine.modules.router.service import RouterService, current
from nx_engine.modules.router.targets import LINE

router = APIRouter()


def _started() -> RouterService:
    """The core starts the router with the workspace. If that failed, the screen tries it
    again. Starting twice does nothing."""
    service = current()
    service.start()
    return service


Service = Annotated[RouterService, Depends(_started)]
Name = Annotated[str, Field(min_length=1, max_length=200)]


def _logs(*actions: str) -> dict[str, list[str]]:
    """Which entries a route leaves in the activity log. A test of `security` checks it."""
    return {"x-audit": list(actions)}


# The gateway


class GatewayChange(ContractModel):
    port: Annotated[int, Field(ge=1024, le=65535)]
    network_access: bool = Field(description="True lets other computers in the network in.")


@router.get("/gateway")
def get_gateway(service: Service) -> GatewayStatus:
    """Return the state of the gateway, its address and the time that it adds."""
    return service.status()


@router.put("/gateway", openapi_extra=_logs("router.gateway_changed"))
def change_gateway(body: GatewayChange, service: Service) -> GatewayStatus:
    """Change the port, or let the local network in."""
    return service.change_listen(body.port, body.network_access)


# Agents and keys


class AgentBody(ContractModel):
    name: Name
    model: str | None = Field(
        default=None,
        description="The usual model: the ID of a model, or `line:` and the ID of a model line.",
    )
    data_class: str | None = None
    region: str | None = None
    user_group: str | None = None

    def values(self) -> AgentValues:
        return AgentValues(
            name=self.name,
            model=self.model,
            data_class=self.data_class,
            region=self.region,
            user_group=self.user_group,
        )


class NewAgent(AgentBody):
    project_id: str


class AgentView(ContractModel):
    agent: Agent
    model: str | None
    model_name: str | None
    model_problem: str | None = Field(description="Why the usual model cannot answer now.")
    data_class: str | None
    region: str | None
    user_group: str | None
    keys: list[KeyInfo]


class NewAgentKey(ContractModel):
    expires_at: UtcDatetime | None = None


class IssuedKey(ContractModel):
    info: KeyInfo
    key: str = Field(description="Shown this one time. The app does not keep it.")


@router.get("/agents")
def list_agents(service: Service, project_id: str | None = None) -> list[AgentView]:
    """List the agents with their addresses and keys."""
    keys = service.agents.keys()
    return [
        _agent_view(service, agent, [k for k in keys if k.agent_id == agent.id])
        for agent in service.list_agents(project_id)
    ]


@router.post("/agents", status_code=201, openapi_extra=_logs("router.agent_added"))
def create_agent(body: NewAgent, service: Service) -> AgentView:
    """Add an agent. It gets an address that stays the same for good."""
    agent = service.add_agent(body.project_id, body.values())
    return _agent_view(service, agent, [])


@router.put("/agents/{agent_id}", openapi_extra=_logs("router.agent_changed"))
def change_agent(agent_id: str, body: AgentBody, service: Service) -> AgentView:
    """Change the name, the usual model or the limits of an agent. Its address stays."""
    agent = service.change_agent(agent_id, body.values())
    return _agent_view(service, agent, list(service.agents.keys(agent_id)))


@router.delete("/agents/{agent_id}", status_code=204, openapi_extra=_logs("router.agent_archived"))
def archive_agent(agent_id: str, service: Service) -> Response:
    """Archive an agent. Its keys stop working, and nobody else gets its address."""
    service.archive_agent(agent_id)
    return Response(status_code=204)


@router.post("/agents/{agent_id}/keys", status_code=201, openapi_extra=_logs("router.key_issued"))
def issue_key(agent_id: str, body: NewAgentKey, service: Service) -> IssuedKey:
    """Make a key for an agent. The answer is the only place where it is ever shown."""
    info, key = service.add_key(agent_id, expires_at=body.expires_at)
    return IssuedKey(info=info, key=key)


@router.delete("/keys/{key_id}", openapi_extra=_logs("router.key_revoked"))
def revoke_key(key_id: str, service: Service) -> KeyInfo:
    """Make a key stop working."""
    return service.revoke_key(key_id)


# Models


class TargetBody(ContractModel):
    name: Name
    kind: ModelKind
    model_id: Name
    base_url: Annotated[str, Field(max_length=2000)]
    upstream_model: Name
    region: str | None = None
    price_path: str | None = None
    api_key: str | None = Field(
        default=None, description="The key of the service. Leave it out to keep the one before."
    )
    session_only: bool = Field(default=False, description="Keep the key only until the app closes.")


class RoutedModelView(ContractModel):
    target: Target
    base_url: str | None = Field(description="None for a version that the app runs itself.")
    upstream_model: str | None
    has_key: bool


class ModelChoice(ContractModel):
    """What can be the usual model of an agent."""

    model: str = Field(description="The ID of a model, or `line:` and the ID of a model line.")
    name: str
    kind: ModelKind
    ready: bool
    reason: str | None = Field(description="Why it cannot answer now.")


@router.get("/targets")
def list_targets(service: Service) -> list[RoutedModelView]:
    """List the models that can get requests."""
    return [_target_view(service, target) for target in service.list_targets()]


@router.get("/choices")
def list_choices(service: Service, project_id: str) -> list[ModelChoice]:
    """List what an agent of this project can use: the model lines of the project, each with
    the version that is live, and the models that the app does not run itself."""
    lines = [LINE + line.id for line in service.lines(project_id)]
    outside = [t.id for t in service.list_targets() if t.version_id is None]
    choices = []
    for model in (*lines, *outside):
        found = service.targets.resolve(model).target
        choices.append(
            ModelChoice(
                model=model,
                name=found.name,
                kind=ModelKind(found.kind),
                ready=found.refusal is None,
                reason=found.refusal.reason if found.refusal else None,
            )
        )
    return choices


@router.post(
    "/targets",
    status_code=201,
    openapi_extra=_logs("router.model_added", "router.model_key_changed"),
)
def add_target(body: TargetBody, service: Service) -> RoutedModelView:
    """Add a model that the app does not run itself, such as a frontier model."""
    return _save_target(body, service, None)


@router.put(
    "/targets/{target_id}", openapi_extra=_logs("router.model_changed", "router.model_key_changed")
)
def change_target(target_id: str, body: TargetBody, service: Service) -> RoutedModelView:
    """Change a model that the app does not run itself."""
    return _save_target(body, service, target_id)


@router.delete("/targets/{target_id}", status_code=204, openapi_extra=_logs("router.model_removed"))
def remove_target(target_id: str, service: Service) -> Response:
    """Remove a model that gets no requests any more."""
    service.remove_target(target_id)
    return Response(status_code=204)


def _save_target(
    body: TargetBody, service: RouterService, target_id: str | None
) -> RoutedModelView:
    target = service.register_target(
        TargetSpec(
            name=body.name,
            kind=body.kind,
            model_id=body.model_id,
            base_url=body.base_url.strip(),
            upstream_model=body.upstream_model,
            region=body.region or None,
            price_path=body.price_path or None,
            secret_name=service.targets.secret_name(target_id),
        ),
        target_id=target_id,
    )
    if body.api_key:
        service.set_target_key(target.id, body.api_key, session_only=body.session_only)
    return _target_view(service, service.get_target(target.id))


def _target_view(service: RouterService, target: Target) -> RoutedModelView:
    row = service.targets.row(target.id)
    return RoutedModelView(
        target=target,
        base_url=row.base_url if row else None,
        upstream_model=row.upstream_model if row else None,
        has_key=row is not None and row.secret_name is not None,
    )


def _agent_view(service: RouterService, agent: Agent, keys: list[KeyInfo]) -> AgentView:
    row = service.agents.get(agent.id)
    model = service.targets.resolve(row.model).target if row.model is not None else None
    return AgentView(
        agent=agent,
        model=row.model,
        model_name=model.name if model else None,
        model_problem=model.refusal.reason if model and model.refusal else None,
        data_class=row.data_class,
        region=row.region,
        user_group=row.user_group,
        keys=keys,
    )

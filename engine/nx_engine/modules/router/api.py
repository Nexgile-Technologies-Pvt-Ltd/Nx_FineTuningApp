"""Routes of `router`. The app adds `/api/v1/router` in front of each path."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Response
from nx_gateway.settings import SpeaksFor
from pydantic import Field

from nx_engine.contracts.router import (
    Agent,
    GatewayStatus,
    ModelKind,
    PausedModel,
    RouteRequest,
    RouterNotFoundError,
    Target,
    TargetSpec,
)
from nx_engine.core.types import ContractModel
from nx_engine.modules.router import (
    confidence_api,
    hard_case_api,
    key_api,
    learned_api,
    log_api,
    price_api,
    replay_api,
    rollout_api,
    shadow_api,
    share_api,
)
from nx_engine.modules.router.agents import AgentValues, KeyInfo
from nx_engine.modules.router.elsewhere import COPY
from nx_engine.modules.router.policies import PolicyDraft, PolicyVersion
from nx_engine.modules.router.policy import RoutingPolicy
from nx_engine.modules.router.policy_words import PolicyWords
from nx_engine.modules.router.routing import (
    DraftReview,
    PolicyComparison,
    TaskTraffic,
    TriedHardCase,
)
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.targets import LINE
from nx_engine.modules.router.web import CandidateView, Service, candidate_view, logs

router = APIRouter()
router.include_router(key_api.router)
router.include_router(log_api.router)
router.include_router(rollout_api.router)
router.include_router(shadow_api.router)
router.include_router(price_api.router)
router.include_router(hard_case_api.router)
router.include_router(replay_api.router)
router.include_router(confidence_api.router)
router.include_router(share_api.router)
router.include_router(learned_api.router)


Name = Annotated[str, Field(min_length=1, max_length=200)]


# The gateway


class GatewayChange(ContractModel):
    port: Annotated[int, Field(ge=1024, le=65535)]
    network_access: bool = Field(description="True lets other computers in the network in.")


@router.get("/gateway")
def get_gateway(service: Service) -> GatewayStatus:
    """Return the state of the gateway, its address and the time that it adds."""
    return service.status()


@router.put("/gateway", openapi_extra=logs("router.gateway_changed"))
def change_gateway(body: GatewayChange, service: Service) -> GatewayStatus:
    """Change the port, or let the local network in."""
    return service.change_listen(body.port, body.network_access)


# Agents


class AgentBody(ContractModel):
    name: Name
    model: str | None = Field(
        default=None,
        description="The usual model: the ID of a model, or `line:` and the ID of a model line.",
    )
    data_class: str | None = None
    region: str | None = None
    user_group: str | None = None
    speaks_for: SpeaksFor | None = Field(
        default=None,
        description="A gateway of yours that names the agent of each request: of its own "
        "`project`, or of `all` projects. Leave it out for a plain agent.",
    )

    def values(self) -> AgentValues:
        return AgentValues(
            name=self.name,
            model=self.model,
            data_class=self.data_class,
            region=self.region,
            user_group=self.user_group,
            speaks_for=self.speaks_for,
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
    speaks_for: SpeaksFor | None
    keys: list[KeyInfo]


@router.get("/agents")
def list_agents(service: Service, project_id: str | None = None) -> list[AgentView]:
    """List the agents with their addresses and keys."""
    keys = service.agents.keys()
    return [
        _agent_view(service, agent, [k for k in keys if k.agent_id == agent.id])
        for agent in service.list_agents(project_id)
    ]


@router.post("/agents", status_code=201, openapi_extra=logs("router.agent_added"))
def create_agent(body: NewAgent, service: Service) -> AgentView:
    """Add an agent. It gets an address that stays the same for good."""
    agent = service.add_agent(body.project_id, body.values())
    service.start()
    return _agent_view(service, agent, [])


@router.put("/agents/{agent_id}", openapi_extra=logs("router.agent_changed"))
def change_agent(agent_id: str, body: AgentBody, service: Service) -> AgentView:
    """Change the name, the usual model or the limits of an agent. Its address stays."""
    agent = service.change_agent(agent_id, body.values())
    return _agent_view(service, agent, list(service.agents.keys(agent_id)))


@router.delete("/agents/{agent_id}", status_code=204, openapi_extra=logs("router.agent_archived"))
def archive_agent(agent_id: str, service: Service) -> Response:
    """Archive an agent. Its keys stop working, and nobody else gets its address."""
    service.archive_agent(agent_id)
    return Response(status_code=204)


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
    pause: PausedModel | None = Field(
        description="It failed several times in a row, so the next models get its requests."
    )
    warnings: list[str] = Field(
        description="What to know about its terms, although it may be used. Written for people."
    )


class AgentModelChoice(ContractModel):
    """What can be the usual model of an agent."""

    model: str = Field(description="The ID of a model, or `line:` and the ID of a model line.")
    name: str
    kind: ModelKind
    ready: bool
    reason: str | None = Field(description="Why it cannot answer now.")


@router.get("/targets")
def list_targets(service: Service) -> list[RoutedModelView]:
    """List the models that can get requests."""
    paused = {pause.target_id: pause for pause in service.status().paused_models}
    return [
        _target_view(service, target, paused.get(target.id)) for target in service.list_targets()
    ]


@router.get("/choices")
def list_choices(service: Service, project_id: str) -> list[AgentModelChoice]:
    """List what an agent or a rule can use: the model lines of the project, each with the
    version that is live, their copies at other places, and the models that the app does not run
    itself."""
    lines = [line.id for line in service.lines(project_id)]
    targets = service.list_targets()
    outside = [t.id for t in targets if t.version_id is None]
    copies = [t.id for t in targets if t.id.startswith(COPY) and t.line_id in lines]
    choices = []
    for model in (*(LINE + line_id for line_id in lines), *copies, *outside):
        found = service.targets.resolve(model).target
        choices.append(
            AgentModelChoice(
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
    openapi_extra=logs("router.model_added", "router.model_key_changed"),
)
def add_target(body: TargetBody, service: Service) -> RoutedModelView:
    """Add a model that the app does not run itself, such as a frontier model."""
    return _save_target(body, service, None)


@router.put(
    "/targets/{target_id}", openapi_extra=logs("router.model_changed", "router.model_key_changed")
)
def change_target(target_id: str, body: TargetBody, service: Service) -> RoutedModelView:
    """Change a model that the app does not run itself."""
    return _save_target(body, service, target_id)


@router.delete("/targets/{target_id}", status_code=204, openapi_extra=logs("router.model_removed"))
def remove_target(target_id: str, service: Service) -> Response:
    """Remove a model that gets no requests any more."""
    service.remove_target(target_id)
    return Response(status_code=204)


# The policy


class PolicyVersionView(ContractModel):
    version: PolicyVersion
    words: PolicyWords | None = Field(description="None when it was changed outside of the app.")
    problem: str | None = Field(description="Why this version cannot become active again.")


class PolicyDraftView(ContractModel):
    draft: PolicyDraft
    words: PolicyWords


class PolicyOverview(ContractModel):
    active: PolicyVersionView
    draft: PolicyDraftView | None
    previous: PolicyVersionView | None = Field(
        description="The newest version before the active one that can become active again."
    )
    traffic: TaskTraffic


class DraftBody(ContractModel):
    policy: RoutingPolicy
    revision: int | None = Field(description="The draft that you have seen. None for a new one.")
    based_on: str | None = Field(
        default=None,
        description="The active version that the person has compared the draft with.",
    )


class DraftActivation(ContractModel):
    revision: int
    reason: Annotated[str, Field(max_length=1000)]


class PolicyReturn(ContractModel):
    version_id: str
    reason: Annotated[str, Field(max_length=1000)] = ""


class RouteTrial(ContractModel):
    agent_id: str
    task: str | None = None
    data_class: str | None = None
    region: str | None = None
    user_group: str | None = None
    has_tools: bool = False
    input_tokens: Annotated[int, Field(ge=0, le=100_000_000)] | None = None
    max_output_tokens: Annotated[int, Field(ge=0, le=100_000_000)] | None = None
    key_id: str | None = Field(default=None, description="Decide as if this key was used.")
    use_draft: bool = Field(default=False, description="Decide with the draft.")
    conversation: Annotated[str, Field(max_length=500)] | None = Field(
        default=None, description="While a task moves in steps, this name decides its side."
    )


class RouteTrialResult(ContractModel):
    """What would happen to a request. The same candidates stand in the decision log."""

    target_id: str | None = Field(description="None when no model is allowed.")
    reason: str
    task: str | None
    unknown_task: bool
    policy_number: int = Field(description="0 for the draft.")
    rule_names: list[str] = Field(description="All rules that fit. The first one decided.")
    limit_names: list[str] = Field(description="The hard limits that counted.")
    candidates: list[CandidateView]
    hard_case: TriedHardCase | None = Field(
        description="Where a hard case would go. None when no rule for hard cases fits."
    )


@router.get("/policy")
def get_policy(service: Service) -> PolicyOverview:
    """Return the active policy, the draft, and the version that one button returns to."""
    return _policy_overview(service)


@router.put("/policy/draft", openapi_extra=logs("router.policy_draft_saved"))
def save_policy_draft(body: DraftBody, service: Service) -> PolicyOverview:
    """Save the draft. No request uses it before it is activated."""
    service.routing.policies.save_draft(body.policy, revision=body.revision, based_on=body.based_on)
    return _policy_overview(service)


@router.delete(
    "/policy/draft", status_code=204, openapi_extra=logs("router.policy_draft_discarded")
)
def discard_policy_draft(service: Service) -> Response:
    """Throw the draft away."""
    service.routing.policies.discard_draft()
    return Response(status_code=204)


@router.get("/policy/draft/review")
def review_policy_draft(service: Service) -> DraftReview:
    """Check the draft, and say in words what it changes."""
    review = service.routing.review()
    if review is None:
        raise RouterNotFoundError(
            "There is no draft of the policy.", next_step="Change the policy to begin one."
        )
    return review


@router.post("/policy/draft/activate", openapi_extra=logs("router.policy_activated"))
def activate_policy_draft(body: DraftActivation, service: Service) -> PolicyOverview:
    """Make the draft the active policy, all of it at once."""
    service.activate_draft(revision=body.revision, reason=body.reason)
    return _policy_overview(service)


@router.post("/policy/return", openapi_extra=logs("router.policy_returned"))
def return_to_policy(body: PolicyReturn, service: Service) -> PolicyOverview:
    """Make an older version active again, exactly as it was."""
    service.return_to(body.version_id, reason=body.reason)
    return _policy_overview(service)


@router.get("/policy/versions")
def list_policy_versions(service: Service) -> list[PolicyVersionView]:
    """List all versions, the newest first."""
    return [_version_view(service, version) for version in service.routing.policies.versions()]


@router.get("/policy/compare")
def compare_policies(service: Service, before: str, after: str) -> PolicyComparison:
    """Say in words what changes from one version to another."""
    policies = service.routing.policies
    return service.routing.compare(policies.get(before).intact(), policies.get(after).intact())


@router.post("/policy/try", openapi_extra={"x-audit": "It only answers what would happen."})
def try_request(body: RouteTrial, service: Service) -> RouteTrialResult:
    """Say which model would get a request, and why. Nothing is sent and nothing is logged."""
    draft = service.routing.policies.draft() if body.use_draft else None
    tried = service.routing.try_out(
        RouteRequest(
            agent_id=body.agent_id,
            task=body.task or None,
            data_class=body.data_class or None,
            region=body.region or None,
            user_group=body.user_group or None,
            conversation_id=body.conversation or None,
            input_tokens=body.input_tokens,
            max_output_tokens=body.max_output_tokens,
        ),
        policy=draft.policy if draft else None,
        has_tools=body.has_tools,
        key_id=body.key_id,
    )
    decision = tried.decision
    return RouteTrialResult(
        target_id=decision.target_id,
        reason=decision.reason,
        task=decision.task,
        unknown_task=tried.unknown_task,
        policy_number=decision.policy_number,
        rule_names=list(tried.rule_names),
        limit_names=list(tried.limit_names),
        candidates=[candidate_view(candidate) for candidate in decision.candidates],
        hard_case=tried.hard_case,
    )


def _policy_overview(service: RouterService) -> PolicyOverview:
    routing = service.routing
    active, draft = routing.policies.active(), routing.policies.draft()
    previous = routing.usable_before(active)
    return PolicyOverview(
        active=_version_view(service, active),
        draft=PolicyDraftView(draft=draft, words=routing.words(draft.policy)) if draft else None,
        previous=_version_view(service, previous) if previous else None,
        traffic=routing.task_traffic(),
    )


def _version_view(service: RouterService, version: PolicyVersion) -> PolicyVersionView:
    return PolicyVersionView(
        version=version,
        words=service.routing.words(version.policy) if version.policy is not None else None,
        problem=service.routing.problem_of(version),
    )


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


def _target_view(
    service: RouterService, target: Target, pause: PausedModel | None = None
) -> RoutedModelView:
    row = service.targets.row(target.id)
    return RoutedModelView(
        target=target,
        base_url=row.base_url if row else None,
        upstream_model=row.upstream_model if row else None,
        has_key=row is not None and row.secret_name is not None,
        pause=pause,
        warnings=list(service.targets.warnings(target.id)),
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
        speaks_for=SpeaksFor(row.speaks_for) if row.speaks_for is not None else None,
        keys=keys,
    )

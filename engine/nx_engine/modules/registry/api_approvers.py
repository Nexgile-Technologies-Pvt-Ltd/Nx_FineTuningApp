"""Routes for who may decide: people who stand in, and tickets in Jira or ServiceNow."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import GateKind
from nx_engine.core import registry as modules
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.registry import views_gates as views
from nx_engine.modules.registry.api_gates import Reason, real_registry
from nx_engine.modules.registry.service import RegistryService
from nx_engine.modules.registry.tickets.service import Draft, Tool
from nx_engine.modules.registry.tickets.tools import ToolKind, ToolSettings

router = APIRouter()

Name = Annotated[str, Field(max_length=200)]


# Who stands in


class GatePersonView(ContractModel):
    id: str
    name: str
    is_approver: bool
    is_shared: bool
    """Several people use this account, so it cannot approve."""


class StandInView(ContractModel):
    id: str
    name: str
    until: UtcDatetime
    reason: str
    named_by: str
    named_at: UtcDatetime


class ApproversView(ContractModel):
    is_team: bool
    """False in the desktop app, where one person decides."""
    can_name: bool
    """Whether you may name somebody who stands in."""
    people: list[GatePersonView]
    stand_ins: list[StandInView]


@router.get("/projects/{project_id}/approvers", openapi_extra={"x-right": "look"})
def list_approvers(project_id: Id) -> ApproversView:
    """Say who may decide at the gates of this project, and who stands in at the moment."""
    modules.get(Projects).get(project_id)  # says so when the caller has no such project
    return _approvers(real_registry(), project_id)


def _approvers(service: RegistryService, project_id: str) -> ApproversView:
    people = sorted(service.people.of(project_id), key=lambda it: it.actor.name.casefold())
    return ApproversView(
        is_team=service.gates.is_team,
        can_name=service.stand_ins.can_name(project_id),
        people=[
            GatePersonView(
                id=it.actor.id,
                name=it.actor.name,
                is_approver=it.may_approve,
                is_shared=it.is_shared,
            )
            for it in people
        ],
        stand_ins=[
            StandInView(
                id=it.id,
                name=it.person.name,
                until=it.until,
                reason=it.reason,
                named_by=it.named_by.name,
                named_at=it.named_at,
            )
            for it in service.stand_ins.in_force(project_id)
        ],
    )


class NewStandIn(ContractModel):
    person_id: Annotated[str, Field(min_length=1, max_length=200)]
    until: UtcDatetime
    reason: Reason


@router.post(
    "/projects/{project_id}/stand-ins",
    # An approver or an admin may do this. The service checks it.
    openapi_extra={"x-right": "look", "x-audit": ["registry.stand_in_named"]},
)
def name_stand_in(project_id: Id, body: NewStandIn) -> ApproversView:
    """Let somebody decide at the gates of this project while an approver is away."""
    service = real_registry()
    service.stand_ins.name(project_id, body.person_id, until=body.until, reason=body.reason)
    return _approvers(service, project_id)


@router.delete(
    "/projects/{project_id}/stand-ins/{stand_in_id}",
    openapi_extra={"x-right": "look", "x-audit": ["registry.stand_in_ended"]},
)
def end_stand_in(project_id: Id, stand_in_id: Id) -> ApproversView:
    """End it before its last day."""
    service = real_registry()
    service.stand_ins.end(project_id, stand_in_id)
    return _approvers(service, project_id)


# Tickets


class TicketAccountView(ContractModel):
    id: str
    name: str
    person_id: str | None
    person_name: str | None
    matched_by: str | None
    """The admin who said who it is. None when the mail is the same, or while nobody is known."""


class TicketToolView(ContractModel):
    kind: ToolKind
    url: str
    account: str
    place: str
    ticket_type: str
    approved_status: str
    refused_status: str
    group: str
    gates: list[GateKind]
    changed_by: str
    changed_at: UtcDatetime
    worked_at: UtcDatetime | None
    problem: str | None
    next_step: str | None
    failed_since: UtcDatetime | None
    next_try_at: UtcDatetime | None
    accounts: list[TicketAccountView]
    """Everybody who has answered a ticket, and which user of the app they are."""


class TicketsView(ContractModel):
    is_team: bool
    tool: TicketToolView | None


@router.get("/projects/{project_id}/ticket-tool", openapi_extra={"x-right": "look"})
def get_ticket_tool(project_id: Id) -> TicketsView:
    """Say where people can also decide by ticket, and whether that works at the moment."""
    modules.get(Projects).get(project_id)
    return _tickets(real_registry(), project_id)


def _tickets(service: RegistryService, project_id: str) -> TicketsView:
    tool = service.tickets.tool(project_id)
    return TicketsView(
        is_team=service.gates.is_team, tool=None if tool is None else _tool_view(service, tool)
    )


def _tool_view(service: RegistryService, tool: Tool) -> TicketToolView:
    settings = tool.settings
    return TicketToolView(
        kind=settings.kind,
        url=settings.url,
        account=settings.account,
        place=settings.place,
        ticket_type=settings.ticket_type,
        approved_status=settings.approved_status,
        refused_status=settings.refused_status,
        group=settings.group,
        gates=list(tool.gates),
        changed_by=tool.changed_by,
        changed_at=tool.changed_at,
        worked_at=tool.worked_at,
        problem=tool.problem,
        next_step=tool.next_step,
        failed_since=tool.failed_since,
        next_try_at=tool.next_try_at,
        accounts=[
            TicketAccountView(
                id=it.id,
                name=it.name,
                person_id=it.person_id,
                person_name=it.person_name,
                matched_by=it.matched_by,
            )
            for it in service.tickets.accounts.of(tool.project_id)
        ],
    )


class TicketToolRequest(ContractModel):
    kind: ToolKind
    url: Annotated[str, Field(min_length=1, max_length=500)]
    account: Name = ""
    """The email of the account in Jira Cloud, or the user name in ServiceNow. Empty for Jira Data
    Center, where an access token is enough."""
    password: Annotated[str, Field(min_length=1, max_length=4000)] | None = None
    """The password, API token or access token. Left out, the stored one stays."""
    place: Annotated[str, Field(min_length=1, max_length=255)]
    """The key of the Jira project, or the ServiceNow table."""
    ticket_type: Name = ""
    approved_status: Name = ""
    refused_status: Name = ""
    group: Name = ""
    gates: Annotated[list[GateKind], Field(min_length=1)]
    allow_address: bool = False
    is_internal: bool = False


@router.put(
    "/projects/{project_id}/ticket-tool",
    openapi_extra={"x-right": "manage", "x-audit": ["registry.ticket_tool_set"]},
)
def set_ticket_tool(project_id: Id, body: TicketToolRequest) -> TicketsView:
    """Send the questions of this project to Jira or ServiceNow too. The app tries the connection
    first, and saves nothing when it does not work."""
    service = real_registry()
    service.tickets.set_up(
        project_id,
        Draft(
            settings=ToolSettings(
                kind=body.kind,
                url=body.url.strip().rstrip("/"),
                account=body.account.strip(),
                place=body.place.strip(),
                ticket_type=body.ticket_type.strip(),
                approved_status=body.approved_status.strip(),
                refused_status=body.refused_status.strip(),
                group=body.group.strip(),
            ),
            gates=tuple(dict.fromkeys(body.gates)),
            password=body.password,
            allow_address=body.allow_address,
            is_internal=body.is_internal,
        ),
    )
    return _tickets(service, project_id)


@router.delete(
    "/projects/{project_id}/ticket-tool",
    openapi_extra={"x-right": "manage", "x-audit": ["registry.ticket_tool_ended"]},
)
def end_ticket_tool(project_id: Id) -> TicketsView:
    """Decide only in the app from now on. The tickets stay in the tool."""
    service = real_registry()
    service.tickets.end(project_id)
    return _tickets(service, project_id)


class TicketAccountRequest(ContractModel):
    account_id: Annotated[str, Field(min_length=1, max_length=300)]
    person_id: Annotated[str, Field(min_length=1, max_length=200)] | None
    """None when this account belongs to nobody of the project."""


@router.put(
    "/projects/{project_id}/ticket-accounts",
    openapi_extra={
        "x-right": "manage",
        "x-audit": ["registry.ticket_account_matched", "registry.ticket_account_unknown"],
    },
)
def match_ticket_account(project_id: Id, body: TicketAccountRequest) -> TicketsView:
    """Say which user of the app an account in the ticket tool belongs to."""
    service = real_registry()
    service.tickets.match(project_id, body.account_id, body.person_id)
    return _tickets(service, project_id)


@router.post(
    "/gates/{gate_id}/ticket",
    openapi_extra={
        "x-right": "look",
        "x-audit": "Changes nothing itself: the app looks at the ticket earlier than planned.",
    },
)
def look_at_ticket(gate_id: Id) -> views.GateView:
    """Look now whether somebody answered the ticket. When the ticket is gone, make a new one."""
    service = real_registry()
    service.tickets.look_now(gate_id)
    return views.gate_view(service, service.gates.get_gate(gate_id))

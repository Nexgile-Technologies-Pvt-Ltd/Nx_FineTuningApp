"""What the screens of the decisions get."""

from __future__ import annotations

from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import (
    MAX_OVERRIDE,
    Gate,
    GateApproval,
    GateDecision,
    GateKind,
    GateSetting,
    GateState,
)
from nx_engine.core import registry as modules
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import ContractModel, UtcDatetime, utc_now
from nx_engine.modules.registry.gates import GateService
from nx_engine.modules.registry.service import RegistryService
from nx_engine.modules.registry.tickets.service import Ticket, TicketStep
from nx_engine.modules.registry.tickets.tools import TOOL_NAMES


class SubjectView(ContractModel):
    type: str
    id: str
    name: str
    version: str


class ChangeView(ContractModel):
    what: str
    before: str | None
    after: str | None


class EvidenceView(ContractModel):
    label: str
    value: str
    is_ok: bool | None
    ref: str | None
    screen_path: str | None


class ProblemView(ContractModel):
    id: str
    reason: str


class MakerView(ContractModel):
    name: str
    did: list[str]
    """For example "trained it"."""


class ApprovalView(ContractModel):
    name: str
    at: UtcDatetime
    reason: str
    named_by: str | None
    """Who let this person stand in while an approver was away. None for an approver."""
    is_outdated: bool
    """The page changed after this approval, so it does not count any more."""


class TicketView(ContractModel):
    tool: str
    """Jira or ServiceNow."""
    key: str | None
    """None while the app could not make it yet."""
    url: str | None
    step: TicketStep
    status: str | None
    """What the tool says about it."""
    note: str | None
    added_at: UtcDatetime
    read_at: UtcDatetime | None
    problem: str | None
    """Why the tool cannot be reached at the moment. Deciding here works all the same."""


class DecisionView(ContractModel):
    id: str
    gate_id: str
    title: str
    is_approved: bool
    is_valid: bool
    """False when it was refused, has ended, or its override is over."""
    reason: str
    requested_by: str
    decided_by: str
    same_person: bool
    decided_at: UtcDatetime
    is_automatic: bool
    by_rule: bool
    """``decided_by`` had allowed it beforehand, and nobody looked at this one."""
    override_by: str | None
    override_ends_at: UtcDatetime | None
    ended_at: UtcDatetime | None
    end_reason: str | None
    approvals: list[ApprovalView]


class GateSummary(ContractModel):
    """One row of the list."""

    id: str
    kind: GateKind
    state: GateState
    title: str
    project_id: str
    problem_count: int
    opened_by: str
    opened_at: UtcDatetime
    changed_at: UtcDatetime
    decision: DecisionView | None
    approvals: list[ApprovalView]
    """Who said yes until now."""
    approvals_needed: int


class GateView(GateSummary):
    made_by: list[MakerView]
    """Who built what this is about. On the team server none of them can approve it."""
    cannot_approve: str | None
    """Why whoever looks at the page cannot approve it. None when they can."""
    is_team: bool
    """False in the desktop app, where one person asks and decides."""
    ticket: TicketView | None
    """The newest ticket about it in Jira or ServiceNow."""
    project_name: str
    line_id: str | None
    subjects: list[SubjectView]
    changes: list[ChangeView]
    evidence: list[EvidenceView]
    problems: list[ProblemView]
    screen_path: str | None
    seen: str
    """Send it back with the answer. The answer is refused when the page changed since."""
    override_ends_before: UtcDatetime
    """The latest end that an override can have."""


class GateSettingView(ContractModel):
    kind: GateKind
    is_on: bool
    can_be_off: bool
    """False on the team server for a release and for the routing (REG-5)."""
    approvals_needed: int
    can_ask_two: bool
    """False in the desktop app, because only one person uses it."""
    reason: str | None
    changed_by: str | None
    changed_at: UtcDatetime | None


def approval_view(approval: GateApproval) -> ApprovalView:
    return ApprovalView(
        name=approval.by.name,
        at=approval.at,
        reason=approval.reason,
        named_by=approval.named_by or None,
        is_outdated=approval.is_outdated,
    )


def decision_view(decision: GateDecision) -> DecisionView:
    override = decision.override
    return DecisionView(
        id=decision.id,
        gate_id=decision.gate_id,
        title=decision.request.title,
        is_approved=decision.is_approved,
        is_valid=decision.is_valid(utc_now()),
        reason=decision.reason,
        requested_by=decision.requested_by.name,
        decided_by=decision.decided_by.name,
        same_person=decision.same_person,
        decided_at=decision.decided_at,
        is_automatic=decision.is_automatic,
        by_rule=decision.by_rule,
        override_by=None if override is None else override.approver_name,
        override_ends_at=None if override is None else override.ends_at,
        ended_at=decision.ended_at,
        end_reason=decision.end_reason,
        approvals=[approval_view(it) for it in decision.approvals],
    )


def gate_summary(gate: Gate) -> GateSummary:
    return GateSummary(
        id=gate.id,
        kind=gate.request.kind,
        state=gate.state,
        title=gate.request.title,
        project_id=gate.request.project_id,
        problem_count=len(gate.request.problems),
        opened_by=gate.opened_by.name,
        opened_at=gate.opened_at,
        changed_at=gate.changed_at,
        decision=None if gate.decision is None else decision_view(gate.decision),
        approvals=[approval_view(it) for it in gate.approvals],
        approvals_needed=gate.approvals_needed,
    )


def gate_view(registry: RegistryService, gate: Gate) -> GateView:
    gates, request = registry.gates, gate.request
    ticket = registry.tickets.of_gate(gate.id)
    is_open = gate.state is GateState.OPEN
    made_by = gate.decision.made_by if gate.decision else gates.who_made(request)
    return GateView(
        **dict(gate_summary(gate)),
        made_by=[MakerView(name=it.actor.name, did=list(it.did)) for it in made_by],
        cannot_approve=gates.why_not_approve(gate, made_by) if is_open else None,
        is_team=gates.is_team,
        ticket=None if ticket is None else ticket_view(registry, ticket),
        project_name=_project_name(request.project_id),
        line_id=request.line_id,
        subjects=[
            SubjectView(type=it.type, id=it.id, name=it.name, version=it.version)
            for it in request.subjects
        ],
        changes=[
            ChangeView(what=it.what, before=it.before, after=it.after) for it in request.changes
        ],
        evidence=[
            EvidenceView(
                label=it.label,
                value=it.value,
                is_ok=it.is_ok,
                ref=it.ref,
                screen_path=it.screen_path,
            )
            for it in request.evidence
        ],
        problems=[ProblemView(id=it.id, reason=it.reason) for it in request.problems],
        screen_path=request.screen_path,
        seen=request.digest,
        override_ends_before=utc_now() + MAX_OVERRIDE,
    )


def ticket_view(registry: RegistryService, ticket: Ticket) -> TicketView:
    tool = registry.tickets.tool(ticket.project_id)
    is_waiting = ticket.step in (TicketStep.NEW, TicketStep.OPEN)
    return TicketView(
        tool=TOOL_NAMES[ticket.tool],
        key=None if ticket.ref is None else ticket.ref.key,
        url=None if ticket.ref is None else ticket.ref.url,
        step=ticket.step,
        status=ticket.status,
        note=ticket.note,
        added_at=ticket.added_at,
        read_at=ticket.read_at,
        problem=tool.problem if tool is not None and is_waiting else None,
    )


def setting_view(gates: GateService, setting: GateSetting) -> GateSettingView:
    return GateSettingView(
        kind=setting.kind,
        is_on=setting.is_on,
        can_be_off=gates.can_be_off(setting.kind),
        approvals_needed=setting.approvals_needed,
        can_ask_two=gates.is_team,
        reason=setting.reason,
        changed_by=None if setting.changed_by is None else setting.changed_by.name,
        changed_at=setting.changed_at,
    )


def _project_name(project_id: str) -> str:
    try:
        return modules.get(Projects).get(project_id).name
    except (ProjectsError, NotAvailableError):
        return project_id

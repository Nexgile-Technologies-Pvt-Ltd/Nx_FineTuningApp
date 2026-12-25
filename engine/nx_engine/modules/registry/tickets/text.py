"""What stands in a ticket. No text of documents goes there, because the page of a gate has none."""

from __future__ import annotations

from datetime import datetime

from nx_engine.contracts.registry import Gate, GateState
from nx_engine.modules.registry.tickets.tools import NewTicket, ToolKind, ToolSettings


def code_of(ticket_id: str) -> str:
    """One word, so that a search in the tool finds it."""
    return "nx" + ticket_id.replace("-", "").lower()


def new_ticket(gate: Gate, ticket_id: str, settings: ToolSettings) -> NewTicket:
    request = gate.request
    parts = [
        f"{gate.opened_by.name} asks for a decision in Nx FineTuningApp, {_when(gate.opened_at)}.",
        "\n".join(["What it is about:", *(f"- {it.name}" for it in request.subjects)]),
    ]
    if request.changes:
        parts.append(
            "\n".join(
                [
                    "What changes:",
                    *(
                        f"- {it.what}: {it.before or 'nothing'} → {it.after}"
                        for it in request.changes
                    ),
                ]
            )
        )
    if request.evidence:
        parts.append(
            "\n".join(
                [
                    "What speaks for it or against it:",
                    *(
                        f"- {it.label}: {it.value}{'' if it.is_ok is not False else ' (not good)'}"
                        for it in request.evidence
                    ),
                ]
            )
        )
    if request.problems:
        parts.append(
            "\n".join(
                ["What must be solved first:", *(f"- {it.reason}" for it in request.problems)]
            )
        )
    parts.append(_how(gate, settings))
    return NewTicket(code=code_of(ticket_id), title=request.title, text="\n\n".join(parts))


def _how(gate: Gate, settings: ToolSettings) -> str:
    if settings.kind is ToolKind.JIRA:
        yes, no = settings.approved_status, settings.refused_status
        how = f"To approve, move this ticket to “{yes}”. To refuse, move it to “{no}”."
    else:
        how = "Approve or reject this record."
    if gate.request.problems:
        how = (
            "Because of these problems it can only be refused here. Only the app can allow it for "
            "a limited time, with the name of a person who answers for it."
        )
    return (
        f"{how} You can also decide in the app, under “Decisions”.\n"
        "Your answer counts when you may approve in this project, and when you did not build this "
        "yourself. When something changes before you answer, this ticket ends and a new one comes."
    )


def last_comment(gate: Gate, new_key: str | None) -> str:
    """Why nobody has to answer the ticket any more."""
    if gate.state is GateState.WITHDRAWN:
        return "The question was withdrawn. Nobody has to decide any more."
    if gate.decision is not None:
        decision = gate.decision
        names = " and ".join(it.by.name for it in decision.approvals) or decision.decided_by.name
        did = "approved" if decision.is_approved else "refused"
        return f"Decided: {names} {did} it, {_when(decision.decided_at)}. Reason: {decision.reason}"
    where = f"ticket {new_key}" if new_key else "a new ticket"
    return (
        "Something changed after this ticket was made, so an answer here does not count any more. "
        f"Please look at {where}, or decide in the app."
    )


def _when(at: datetime) -> str:
    return f"{at:%Y-%m-%d %H:%M} UTC"

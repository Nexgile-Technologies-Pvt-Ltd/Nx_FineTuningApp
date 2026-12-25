"""Routes for agents and for the person who answers them."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Request
from pydantic import Field

from nx_engine.core import host
from nx_engine.core.errors import InvalidError
from nx_engine.core.types import ContractModel, Id

from .agents.errands import Errand, digest_of, kind_of, the_agent
from .agents.inside import Inside
from .agents.words import words_for
from .service import service

router = APIRouter()

LARGEST_BODY = 200_000
"""Bytes of a call that waits for a person."""
ONLY_A_PERSON = "A person answers what an agent asks."


class ToolCall(ContractModel):
    """The use of one tool by an agent."""

    tool: str = Field(pattern="^[a-z][a-z_]{0,63}$")
    values: str = Field(pattern="^[0-9a-f]{64}$", description="SHA-256 of what the tool was given")


class NewErrand(ContractModel):
    """A call, exactly as the agent will send it after a yes."""

    method: str = Field(pattern="^(POST|DELETE)$")
    path: str = Field(max_length=500, description="From `/api/v1/` on")
    body: Any = None


class ErrandAnswer(ContractModel):
    allow: bool
    reason: str = Field(default="", max_length=500)


class CallTooLargeError(InvalidError):
    code = "api.call_too_large"

    def __init__(self) -> None:
        super().__init__(
            "This call is too large for a person to judge.", next_step="Ask for a smaller step."
        )


@router.post(
    "/agent-calls",
    status_code=204,
    openapi_extra={"x-right": "look", "x-audit": ["api.agent_called", "api.agent_stopped"]},
)
def note_agent_call(body: ToolCall) -> None:
    """Write the use of a tool into the activity log, before the tool does anything. Refused for an agent that
    repeats itself without end."""
    service().tool_calls.note(body.tool, body.values)


@router.post(
    "/projects/{project_id}/errands",
    openapi_extra={"x-right": "build", "x-audit": ["api.errand_asked"]},
)
def ask_a_person(project_id: Id, body: NewErrand, request: Request) -> Errand:
    """Ask a person to allow one call that costs money or deletes something. The app writes what the person
    reads, from the call itself. The same call again returns the errand that is there."""
    the_agent()
    if len(json.dumps(body.body)) > LARGEST_BODY:
        raise CallTooLargeError
    found, kind = kind_of(body.method, body.path, body.body)
    app = host.current().app
    assert app is not None
    inside = Inside(app, request.headers)
    words = words_for(found.route, found.ids, body.body, inside)
    digest = digest_of(body.method, body.path, body.body)
    return service().errands.add(project_id, digest, kind, words)


@router.get("/errands", openapi_extra={"x-right": "look"})
def list_errands(open_only: bool = False) -> Sequence[Errand]:
    """List what agents want to do and what became of it, the newest 50 first."""
    return service().errands.list(open_only=open_only)


@router.get("/errands/{errand_id}", openapi_extra={"x-right": "look"})
def get_errand(errand_id: Id) -> Errand:
    """Return one errand, with the answer of the person when there is one."""
    return service().errands.get(errand_id)


@router.post(
    "/errands/{errand_id}/answer",
    openapi_extra={
        "x-right": "approve",
        "x-internal": ONLY_A_PERSON,
        "x-audit": ["api.errand_decided"],
    },
)
def answer_errand(errand_id: Id, body: ErrandAnswer) -> Errand:
    """Say yes or no. A yes counts for this one call, once, and for one hour."""
    return service().errands.decide(errand_id, allow=body.allow, reason=body.reason)

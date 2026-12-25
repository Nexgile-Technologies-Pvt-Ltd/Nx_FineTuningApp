"""Routes for the keys of agents."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.core.types import ContractModel, Money, UtcDatetime
from nx_engine.modules.router.agents import LONGEST_OVERLAP, KeyInfo, KeyValues
from nx_engine.modules.router.web import Service, logs, money_view

router = APIRouter()

#: What a screen can count exactly. No minute has more.
Most = Annotated[int, Field(ge=1, le=10**12)]


class AgentKeyBody(ContractModel):
    expires_at: UtcDatetime | None = Field(default=None, description="Leave it out for no end.")
    tasks: list[str] | None = Field(
        default=None, description="The only tasks this key is for. Leave it out for every task."
    )
    requests_per_minute: Most | None = None
    tokens_per_minute: Most | None = Field(default=None, description="In and out together.")
    expensive_per_hour: Most | None = Field(
        default=None,
        description="Requests for expensive models: all frontier models, and those that get "
        "the hard cases. Above it, the other models get them.",
    )

    def values(self) -> KeyValues:
        return KeyValues(
            expires_at=self.expires_at,
            tasks=self.tasks,
            requests_per_minute=self.requests_per_minute,
            tokens_per_minute=self.tokens_per_minute,
            expensive_per_hour=self.expensive_per_hour,
        )


class KeyReplacement(ContractModel):
    overlap_hours: Annotated[int, Field(ge=0, le=LONGEST_OVERLAP // timedelta(hours=1))] = Field(
        default=24, description="How long the old key goes on working. 0 ends it at once."
    )
    expires_at: UtcDatetime | None = Field(
        default=None, description="The end of the new key. Leave it out for no end."
    )


class KeyUseView(ContractModel):
    key_id: str
    requests: int
    refused: int = Field(description="By a limit, a budget or a rule. Part of the requests.")
    failed: int
    input_tokens: int
    output_tokens: int
    costs: list[Money] = Field(description="One for each currency.")


class IssuedKey(ContractModel):
    info: KeyInfo
    key: str = Field(description="Shown this one time. The app does not keep it.")


@router.post("/agents/{agent_id}/keys", status_code=201, openapi_extra=logs("router.key_issued"))
def issue_key(agent_id: str, body: AgentKeyBody, service: Service) -> IssuedKey:
    """Make a key for an agent. The answer is the only place where it is ever shown."""
    info, key = service.add_key(agent_id, body.values())
    return IssuedKey(info=info, key=key)


@router.get("/agents/{agent_id}/key-use")
def use_of_keys(
    agent_id: str, service: Service, days: Annotated[int, Query(ge=1, le=3650)] = 30
) -> list[KeyUseView]:
    """What came with each key of an agent in the last days. A key without a request is not
    in the list."""
    return [
        KeyUseView(
            key_id=use.key_id,
            requests=use.requests,
            refused=use.refused,
            failed=use.failed,
            input_tokens=use.input_tokens,
            output_tokens=use.output_tokens,
            costs=[view for cost in use.costs if (view := money_view(cost)) is not None],
        )
        for use in service.use_of_keys(agent_id, days=days)
    ]


@router.put("/keys/{key_id}", openapi_extra=logs("router.key_changed"))
def change_key(key_id: str, body: AgentKeyBody, service: Service) -> KeyInfo:
    """Change the tasks, the end or the limits of a key. The key itself stays the same."""
    return service.change_key(key_id, body.values())


@router.post("/keys/{key_id}/replace", status_code=201, openapi_extra=logs("router.key_replaced"))
def replace_key(key_id: str, body: KeyReplacement, service: Service) -> IssuedKey:
    """Make a new key with the same tasks and limits. For a while, both work."""
    info, key = service.replace_key(
        key_id, overlap=timedelta(hours=body.overlap_hours), expires_at=body.expires_at
    )
    return IssuedKey(info=info, key=key)


@router.delete("/keys/{key_id}", openapi_extra=logs("router.key_revoked"))
def revoke_key(key_id: str, service: Service) -> KeyInfo:
    """Make a key stop working."""
    return service.revoke_key(key_id)

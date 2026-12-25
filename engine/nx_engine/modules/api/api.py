"""Routes of `api`. The app adds `/api/v1/api` in front of each path.

The switch and the keys are only for the app itself: a script must not make a key for itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.api import MAX_NAME_LENGTH, Access, Api, ApiKey, NewApiKey
from nx_engine.core import host, registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .reference import for_scripts

router = APIRouter()

ONLY_A_PERSON = "A person decides which scripts may call the app, and for how long."


class AccessWanted(ContractModel):
    """Whether scripts can call the app, and at which port."""

    on: bool
    port: int = Field(ge=1024, le=65535)


class KeyWanted(ContractModel):
    """A key for one script, or for a few that belong together."""

    name: str = Field(max_length=MAX_NAME_LENGTH, description="Which script it is for")
    ends_at: UtcDatetime


@router.get("/access", openapi_extra={"x-right": "desktop_only", "x-internal": ONLY_A_PERSON})
def get_access() -> Access:
    """Return whether scripts can call the app, and where."""
    return registry.get(Api).access()


@router.put(
    "/access",
    openapi_extra={
        "x-right": "desktop_only",
        "x-internal": ONLY_A_PERSON,
        "x-audit": ["api.access_changed"],
    },
)
def change_access(body: AccessWanted) -> Access:
    """Turn the API on or off, or move it to another port."""
    return registry.get(Api).change_access(on=body.on, port=body.port)


@router.get("/keys", openapi_extra={"x-right": "desktop_only", "x-internal": ONLY_A_PERSON})
def list_keys() -> Sequence[ApiKey]:
    """List the keys, newest first."""
    return registry.get(Api).list_keys()


@router.post(
    "/keys",
    status_code=201,
    openapi_extra={
        "x-right": "desktop_only",
        "x-internal": ONLY_A_PERSON,
        "x-audit": ["api.key_made"],
    },
)
def make_key(body: KeyWanted) -> NewApiKey:
    """Make a key. This is the only answer that holds it."""
    return registry.get(Api).make_key(body.name, body.ends_at)


@router.delete(
    "/keys/{key_id}",
    openapi_extra={
        "x-right": "desktop_only",
        "x-internal": ONLY_A_PERSON,
        "x-audit": ["api.key_taken_back"],
    },
)
def take_back_key(key_id: Id) -> ApiKey:
    """End a key now, for good."""
    return registry.get(Api).take_back_key(key_id)


@router.get("/reference", openapi_extra={"x-right": "everyone"})
def get_reference() -> dict[str, Any]:
    """Return the description of every route that a script can use, in the OpenAPI format."""
    app = host.current().app
    assert app is not None
    return for_scripts(app.openapi(), registry.get(Api).access().address)

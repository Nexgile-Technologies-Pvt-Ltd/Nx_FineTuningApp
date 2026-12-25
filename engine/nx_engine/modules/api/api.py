"""Routes of `api`. The app adds `/api/v1/api` in front of each path.

The switch and the keys are only for the app itself: a script must not make a key for itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.api import MAX_NAME_LENGTH, Access, Api, ApiKey, KeyKind, NewApiKey
from nx_engine.core import host, registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .api_agents import router as agents_router
from .api_tuning import router as tuning_router
from .reference import for_scripts
from .run_copies.sender import RunCopy
from .run_copies.targets import RunTarget, TargetWanted
from .service import service

router = APIRouter()
router.include_router(agents_router)
router.include_router(tuning_router)

ONLY_A_PERSON = "A person decides which scripts may call the app, and for how long."
RUNS_LEAVE = "A person decides whether copies of runs leave the app, and where they go."


class AccessWanted(ContractModel):
    """Whether scripts can call the app, and at which port."""

    on: bool
    port: int = Field(ge=1024, le=65535)


class KeyWanted(ContractModel):
    """A key for one script, or for a few that belong together."""

    name: str = Field(max_length=MAX_NAME_LENGTH, description="Which script or agent it is for")
    kind: KeyKind = KeyKind.SCRIPT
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
    return registry.get(Api).make_key(body.name, body.ends_at, body.kind)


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
    return for_scripts(app, registry.get(Api).access().address)


# --- copies of runs in MLflow or Weights & Biases ---


class TargetSwitch(ContractModel):
    on: bool


@router.get("/projects/{project_id}/run-target", openapi_extra={"x-right": "look"})
def get_run_target(project_id: Id) -> RunTarget | None:
    """Return the tool that gets a copy of the runs of this project, and whether it works. Null when there is
    none."""
    return service().sender.targets.get(project_id)


@router.put(
    "/projects/{project_id}/run-target",
    openapi_extra={
        "x-right": "manage",
        "x-internal": RUNS_LEAVE,
        "x-audit": ["api.run_target_saved"],
    },
)
def save_run_target(project_id: Id, body: TargetWanted) -> RunTarget:
    """Send copies of the runs of this project to MLflow or Weights & Biases."""
    return service().sender.targets.save(project_id, body)


@router.post(
    "/projects/{project_id}/run-target/switch",
    openapi_extra={
        "x-right": "manage",
        "x-internal": RUNS_LEAVE,
        "x-audit": ["api.run_target_turned"],
    },
)
def turn_run_target(project_id: Id, body: TargetSwitch) -> RunTarget:
    """Stop sending for a while, or go on."""
    return service().sender.targets.turn(project_id, on=body.on)


@router.post(
    "/projects/{project_id}/run-target/try",
    openapi_extra={
        "x-right": "build",
        "x-audit": "Changes nothing that a person decides: the app only tries again now.",
    },
)
def try_run_target(project_id: Id) -> RunTarget:
    """Ask the tool now whether it is there and takes the key, and do not wait for the next turn."""
    return service().sender.check(project_id)


@router.delete(
    "/projects/{project_id}/run-target",
    status_code=204,
    openapi_extra={
        "x-right": "manage",
        "x-internal": RUNS_LEAVE,
        "x-audit": ["api.run_target_removed"],
    },
)
def remove_run_target(project_id: Id) -> None:
    """Send nothing more, and forget the key. The copies that are there stay."""
    service().sender.targets.remove(project_id)


@router.get("/projects/{project_id}/run-copies", openapi_extra={"x-right": "look"})
def list_run_copies(project_id: Id) -> Sequence[RunCopy]:
    """List the runs that have a copy in the tool, the newest first, with a link to each."""
    return service().sender.copies(project_id)

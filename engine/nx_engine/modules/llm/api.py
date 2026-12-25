"""Routes of `llm`. The app adds `/api/v1/llm` in front of each path.

There is no route that calls a model with a free text. Each feature does that itself, for its
own purpose.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Annotated, Any, cast

from fastapi import APIRouter
from pydantic import Field, SecretStr

from nx_engine.contracts.llm import Llm
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.llm.answers import KEEP_DAYS
from nx_engine.modules.llm.connections import (
    DEFAULT_PARALLEL,
    MOST_GPUS,
    MOST_PARALLEL,
    Connection,
    ConnectionDraft,
    OfferedModel,
)
from nx_engine.modules.llm.kinds import KINDS, ConnectionKind
from nx_engine.modules.llm.service import LlmService

router = APIRouter()


def _logs(*actions: str) -> dict[str, Any]:
    """Which entries a route leaves in the activity log. A test of `security` checks it."""
    return {"x-audit": list(actions)}


def _service() -> LlmService:
    """These routes exist only while the real module is enabled, so the real one answers."""
    return cast(LlmService, registry.get(Llm))


# --- what the screens get and send ---------------------------------------------


class OfferedModelModel(ContractModel):
    model_id: Annotated[str, Field(max_length=200)]
    """In the catalogue."""

    service_name: Annotated[str, Field(max_length=200)]
    """What the service calls exactly this model."""


class ConnectionOut(ContractModel):
    id: str
    name: str
    kind: ConnectionKind
    base_url: str
    path: str
    gpu: str | None
    """The GPU that is paid by the hour. None for a price for each token."""

    gpu_count: int
    max_parallel: int
    models: list[OfferedModelModel]
    has_key: bool
    address_allowed: bool
    """Whether the app may send questions to this address."""

    address_internal: bool
    """Whether it was allowed as an address inside the network or on this computer."""

    created_at: UtcDatetime
    updated_at: UtcDatetime


class ConnectionIn(ContractModel):
    name: Annotated[str, Field(max_length=200)]
    kind: ConnectionKind
    base_url: Annotated[str | None, Field(max_length=2000)] = None
    path: Annotated[str | None, Field(max_length=200)] = None
    gpu: Annotated[str | None, Field(max_length=200)] = None
    """Its name in the price book, for a server that is paid by the hour."""

    gpu_count: Annotated[int | None, Field(ge=1, le=MOST_GPUS)] = None
    """One, when nobody says it."""
    max_parallel: Annotated[int, Field(ge=1, le=MOST_PARALLEL)] = DEFAULT_PARALLEL
    models: Annotated[list[OfferedModelModel] | None, Field(max_length=500)] = None
    """Without a list, every model of this provider in the catalogue."""

    key: Annotated[SecretStr | None, Field(max_length=4000)] = None
    """Left out, the key stays as it is. No route ever returns it."""

    session_only: bool = False
    allow_address: bool | None = None
    """No closes the address again. Left out, it stays as it is."""

    internal: bool = False

    def to_draft(self) -> ConnectionDraft:
        models = self.models
        return ConnectionDraft(
            name=self.name,
            kind=self.kind,
            base_url=self.base_url,
            path=self.path,
            gpu=self.gpu,
            gpu_count=self.gpu_count or 1,
            max_parallel=self.max_parallel,
            models=None if models is None else _offered(models),
            key=self.key.get_secret_value() if self.key else None,
            session_only=self.session_only,
            allow_address=self.allow_address,
            internal=self.internal,
        )


class ConnectionKindOut(ContractModel):
    kind: ConnectionKind
    title: str
    base_url: str | None
    path: str | None
    source_url: str
    read_on: date


class ConnectionsOut(ContractModel):
    connections: list[ConnectionOut]
    kinds: list[ConnectionKindOut]


class ConnectionCheckOut(ContractModel):
    works: bool
    detail: str
    next_step: str
    missing: list[OfferedModelModel]


class KeptAnswersOut(ContractModel):
    count: int
    keep_days: int


# --- routes --------------------------------------------------------------------


@router.get("/connections")
def list_connections() -> ConnectionsOut:
    """The services that the user set up, and the kinds of service that the app knows."""
    connections = _service().connections
    return ConnectionsOut(
        connections=[_connection(connection) for connection in connections.list()],
        kinds=[
            ConnectionKindOut(
                kind=kind,
                title=info.title,
                base_url=info.base_url,
                path=info.path,
                source_url=info.source_url,
                read_on=info.read_on,
            )
            for kind, info in KINDS.items()
        ],
    )


@router.post("/connections", status_code=201, openapi_extra=_logs("llm.connection_added"))
def add_connection(body: ConnectionIn) -> ConnectionOut:
    """Set up a service that answers for some models. Its key goes into the secret store."""
    return _connection(_service().connections.add(body.to_draft()))


@router.put("/connections/{connection_id}", openapi_extra=_logs("llm.connection_changed"))
def change_connection(connection_id: str, body: ConnectionIn) -> ConnectionOut:
    """Change a connection. Without a new key, it keeps the one that it has."""
    return _connection(_service().connections.change(connection_id, body.to_draft()))


@router.delete(
    "/connections/{connection_id}",
    status_code=204,
    openapi_extra=_logs("llm.connection_removed"),
)
def remove_connection(connection_id: str) -> None:
    """Remove a connection and its key. Its models then need another way to answer."""
    _service().connections.remove(connection_id)


@router.post(
    "/connections/{connection_id}/check",
    openapi_extra={"x-audit": "Changes nothing: it asks the service for its list of models."},
)
def check_connection(connection_id: str) -> ConnectionCheckOut:
    """Try the key. It costs nothing, and no text of the user leaves the app."""
    found = _service().connections.check(connection_id)
    return ConnectionCheckOut(
        works=found.works,
        detail=found.detail,
        next_step=found.next_step,
        missing=_models(found.missing),
    )


@router.get("/answers")
def kept_answers() -> KeptAnswersOut:
    """How many answers are kept, so that the same question is not paid for twice."""
    return KeptAnswersOut(count=_service().answers.count(), keep_days=KEEP_DAYS)


@router.delete("/answers", openapi_extra=_logs("llm.answers_cleared"))
def clear_kept_answers() -> KeptAnswersOut:
    """Delete all kept answers. The same questions are asked, and paid for, again."""
    service = _service()
    service.forget_answers()
    return KeptAnswersOut(count=service.answers.count(), keep_days=KEEP_DAYS)


def _connection(connection: Connection) -> ConnectionOut:
    connections = _service().connections
    permission = connections.permission(connection)
    return ConnectionOut(
        id=connection.id,
        name=connection.name,
        kind=connection.kind,
        base_url=connection.base_url,
        path=connection.path,
        gpu=connection.gpu,
        gpu_count=connection.gpu_count,
        max_parallel=connection.max_parallel,
        models=_models(connection.models),
        has_key=connections.has_key(connection),
        address_allowed=permission is not None,
        address_internal=permission is not None and permission.internal,
        created_at=connection.created_at,
        updated_at=connection.updated_at,
    )


def _models(models: Sequence[OfferedModel]) -> list[OfferedModelModel]:
    return [OfferedModelModel(model_id=m.model_id, service_name=m.service_name) for m in models]


def _offered(models: Sequence[OfferedModelModel]) -> tuple[OfferedModel, ...]:
    return tuple(OfferedModel(model_id=m.model_id, service_name=m.service_name) for m in models)

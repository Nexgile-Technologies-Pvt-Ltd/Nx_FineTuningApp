"""Routes of `serving`. The app adds `/api/v1/serving` in front of each path."""

from __future__ import annotations

from enum import StrEnum
from typing import Self

from fastapi import APIRouter
from pydantic import Field, model_validator

from nx_engine.contracts.serving import Endpoint, EndpointState, Engine, ModelRef, Purpose
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.serving import (
    build_api,
    chat_api,
    figure_api,
    guard_api,
    line_api,
    outside_api,
    scale_api,
)
from nx_engine.modules.serving.service import service

router = APIRouter()
router.include_router(chat_api.router)
router.include_router(line_api.router)
router.include_router(figure_api.router)
router.include_router(guard_api.router)
router.include_router(scale_api.router)
router.include_router(build_api.router)
router.include_router(outside_api.router)


class ModelServer(ContractModel):
    """A model that answers on this computer. Its key and its address stay in the engine."""

    id: Id
    name: str
    version_id: str | None = None
    base_model_id: str | None = None
    line_id: str | None = None
    purpose: Purpose
    is_test: bool = Field(description='The screen then says "test, not released".')
    is_live: bool = Field(False, description="It answers the real users of its model line.")
    engine: Engine
    state: EndpointState
    step: str | None = None
    precision: str | None = Field(None, description='For example "4 bit".')
    context_tokens: int | None = None
    memory_bytes: int | None = Field(None, description="Servers with one base model share it.")
    servers: int = Field(1, description="So many answer for it, each on a GPU of its own.")
    restarts: int = Field(description="How often it started again after it stopped by itself.")
    created_at: UtcDatetime
    ready_at: UtcDatetime | None = None
    reason: str | None = None
    next_step: str | None = None

    @classmethod
    def of(cls, endpoint: Endpoint) -> Self:
        """Everything but the key and the address."""
        return cls(
            id=endpoint.id,
            name=endpoint.model_name,
            version_id=endpoint.model.version_id,
            base_model_id=endpoint.model.base_model_id,
            line_id=endpoint.line_id,
            purpose=endpoint.purpose,
            is_test=endpoint.is_test,
            is_live=service().lines.is_live(endpoint.id),
            engine=endpoint.engine,
            state=endpoint.state,
            step=endpoint.step,
            precision=endpoint.precision,
            context_tokens=endpoint.context_tokens,
            memory_bytes=endpoint.memory_bytes,
            servers=endpoint.servers,
            restarts=endpoint.restarts,
            created_at=endpoint.created_at,
            ready_at=endpoint.ready_at,
            reason=endpoint.reason,
            next_step=endpoint.next_step,
        )


class ModelServerList(ContractModel):
    """All that are not stopped, newest first."""

    items: list[ModelServer]


class TestPurpose(StrEnum):
    """What a person can start by hand. A release goes through the model line."""

    TEST_CHAT = "test_chat"
    EVALUATION = "evaluation"


class NewModelServer(ContractModel):
    """Which model to start. Name a version or a base model."""

    version_id: str | None = Field(None, max_length=100)
    base_model_id: str | None = Field(None, max_length=200)
    purpose: TestPurpose = TestPurpose.TEST_CHAT

    @model_validator(mode="after")
    def _one_of_the_two(self) -> Self:
        if (self.version_id is None) == (self.base_model_id is None):
            raise ValueError("Name either a version or a base model.")
        return self


@router.get("/servers")
def list_servers() -> ModelServerList:
    """List the model servers of this computer."""
    return ModelServerList(items=[ModelServer.of(e) for e in service().endpoints()])


@router.get("/servers/{endpoint_id}")
def get_server(endpoint_id: Id) -> ModelServer:
    """Return one model server, also one that has stopped."""
    return ModelServer.of(service().get(endpoint_id))


@router.post("/servers", status_code=202, openapi_extra={"x-audit": ["serving.model_started"]})
def start_server(body: NewModelServer) -> ModelServer:
    """Start a model for a test. It returns at once, and the model loads in the background."""
    ref = ModelRef(version_id=body.version_id, base_model_id=body.base_model_id)
    return ModelServer.of(service().start(ref, Purpose(body.purpose.value)))


@router.post("/servers/{endpoint_id}/stop", openapi_extra={"x-audit": ["serving.model_stopped"]})
def stop_server(endpoint_id: Id) -> ModelServer:
    """Stop a model and free its memory. One that failed is taken off the list."""
    return ModelServer.of(service().stop(endpoint_id))

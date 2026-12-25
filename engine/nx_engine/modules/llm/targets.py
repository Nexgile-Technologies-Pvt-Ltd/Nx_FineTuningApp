"""Finds what can run a model: a connection of the user, or a model server on this computer."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from nx_engine.contracts import serving
from nx_engine.contracts.catalogue import (
    Catalogue,
    CatalogueError,
    ModelEntry,
    ModelKind,
)
from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.llm import (
    CancelToken,
    LocalOnlyError,
    ModelNotAvailableError,
    ModelNotReadyError,
    ModelRoute,
    Place,
    RequestNotValidError,
)
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.contracts.security import EgressPurpose, SecurityError
from nx_engine.contracts.serving import Endpoint, EndpointState, Engine, ModelRef, Serving
from nx_engine.core.errors import AppError
from nx_engine.modules.llm.connections import Connection, Connections, is_here
from nx_engine.modules.llm.gpu_time import Gpus
from nx_engine.modules.llm.sender import Address
from nx_engine.modules.llm.services import OpenAiService

LOCAL_PARALLEL = 4
"""Calls at the same time to one local model server (proposed). It queues more by itself, and a
call that waits there looks like one that hangs."""

LOCAL_SILENCE_SECONDS = 600.0
"""A long text can take minutes on a computer without a GPU before the first word comes."""

ASK_AGAIN_SECONDS = 5.0
_LOOK_EVERY_SECONDS = 0.5

_COUNTS_WITH = {Engine.LLAMA_CPP: "content", Engine.VLLM: "messages"}


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    """Where a question goes."""

    title: str
    """The name of the service for people."""

    address: Address
    model_name: str
    path: str
    """The way of buying, for the ledger."""

    context_tokens: int | None
    gpus: Gpus | None = None
    """What works on the answer, when it is a GPU of the user's own."""

    version: str = ""
    """Only for local models, whose exact weights are known."""

    is_local: bool = False

    def silence(self, wanted: float) -> float:
        """How many seconds it may stay silent."""
        return max(wanted, LOCAL_SILENCE_SECONDS) if self.is_local else wanted


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    """What would run, known before anything starts. The answers are kept under `identity`."""

    model: ModelEntry
    identity: str
    ref: ModelRef | None
    """Set when a server on this computer has to run the model."""

    local_only: bool = False
    """The texts may not leave this computer."""

    endpoint_id: str | None = None
    """The server that runs `ref` already."""


class Targets:
    def __init__(
        self,
        catalogue: Catalogue,
        connections: Connections,
        get_serving: Callable[[], Serving],
        get_versions: Callable[[], Registry],
        this_gpu: Callable[[], str | None],
    ) -> None:
        self._catalogue = catalogue
        self._connections = connections
        self._get_serving = get_serving
        self._get_versions = get_versions
        self._this_gpu = this_gpu

    def plan(
        self,
        model_id: str,
        version_id: str | None = None,
        *,
        local_only: bool = False,
        endpoint_id: str | None = None,
    ) -> Plan:
        """Decide what runs the model. A connection that the user set up comes first, unless the
        caller names a server on this computer that runs it already."""
        model = self._catalogue.get_model(model_id)
        if version_id is None and model.kind is ModelKind.TUNED:
            version_id = model.id
        if version_id is not None:
            self._check_version(model, version_id)
            return Plan(
                model=model,
                identity=f"version:{version_id}",
                ref=ModelRef.version(version_id),
                endpoint_id=endpoint_id,
            )
        if endpoint_id is None and (offered := self._offering(model_id, local_only)):
            connection, name = offered
            return Plan(
                model=model,
                identity=f"{connection.base_url}#{name}",
                ref=None,
                local_only=local_only,
            )
        if model.kind is ModelKind.HOSTED:
            if local_only:
                raise LocalOnlyError(model.name)
            raise ModelNotAvailableError(
                f"There is no connection that offers {model.name}.",
                "Add one in Model catalogue, under “Connections”.",
            )
        return Plan(
            model=model,
            identity=f"local:{self._weights(model)}",
            ref=ModelRef.base(model.id),
            endpoint_id=endpoint_id,
        )

    def parallel(
        self, model_id: str, version_id: str | None = None, local_only: bool = False
    ) -> int:
        """How many calls for this model make sense at the same time."""
        offered = None if version_id else self._offering(model_id, local_only)
        return offered[0].max_parallel if offered else LOCAL_PARALLEL

    def open(
        self, plan: Plan, *, wait_seconds: float = 0.0, cancel: CancelToken | None = None
    ) -> Target:
        """The address to call. Starts the model server when that is needed."""
        if plan.ref is not None:
            return self._local(plan, plan.ref, wait_seconds, cancel)
        offered = self._offering(plan.model.id, plan.local_only)
        if offered is None:  # removed or changed a moment ago
            raise ModelNotAvailableError(
                f"The connection for {plan.model.name} is gone.",
                "Add one in Model catalogue, under “Connections”.",
            )
        connection, name = offered
        try:
            address = self._connections.address(connection)
        except SecurityError as error:
            raise ModelNotAvailableError(
                f"The app cannot use the key of “{connection.name}”. {error.detail}",
                f"{error.next_step}",
            ) from error
        return Target(
            title=f"“{connection.name}”",
            address=address,
            model_name=name,
            path=connection.path,
            context_tokens=plan.model.context_length.value,
            gpus=self._behind(connection),
        )

    def _behind(self, connection: Connection) -> Gpus | None:
        if connection.path == THIS_COMPUTER:
            return self._here()
        if connection.gpu is None:
            return None
        return Gpus(connection.path, connection.gpu, connection.gpu_count)

    def _here(self) -> Gpus | None:
        name = self._this_gpu()
        return Gpus(THIS_COMPUTER, name) if name else None

    def describe(self, plan: Plan, target: Target | None) -> ModelRoute:
        """Where the plan leads. `target` is the open connection, if it goes to one."""
        gpus = self._here() if target is None else target.gpus
        gpu, gpu_count = (gpus.name, gpus.count) if gpus else (None, 1)
        if target is None:
            return ModelRoute(
                place=Place.THIS_COMPUTER,
                detail="A model server on this computer answers.",
                stays_here=True,
                price_path=THIS_COMPUTER,
                gpu=gpu,
                gpu_count=gpu_count,
                parallel=LOCAL_PARALLEL,
            )
        return ModelRoute(
            place=Place.CONNECTION,
            detail=f"The connection {target.title} answers.",
            stays_here=is_here(target.address.base_url),
            price_path=target.path,
            gpu=gpu,
            gpu_count=gpu_count,
            parallel=target.address.max_parallel,
        )

    def _offering(self, model_id: str, local_only: bool) -> tuple[Connection, str] | None:
        offered = self._connections.offering(model_id)
        if offered and local_only and not is_here(offered[0].base_url):
            return None
        return offered

    def _local(
        self, plan: Plan, ref: ModelRef, wait_seconds: float, cancel: CancelToken | None
    ) -> Target:
        name = plan.model.name
        try:
            server = self._get_serving()
            if plan.endpoint_id is None:
                endpoint = server.start(ref, serving.Purpose.EVALUATION)
            else:
                endpoint = server.get(plan.endpoint_id)
                if endpoint.model != ref:
                    raise RequestNotValidError(
                        f"The model server that was named does not run {name}.",
                        "Start the model again, then ask.",
                    )
            until = time.monotonic() + wait_seconds
            while endpoint.state is EndpointState.STARTING and time.monotonic() < until:
                if (cancel or CancelToken()).wait(_LOOK_EVERY_SECONDS):
                    break
                endpoint = server.get(endpoint.id)
        except RequestNotValidError:
            raise
        except (serving.ServingError, CatalogueError, AppError) as error:
            detail = getattr(error, "detail", str(error))
            raise ModelNotAvailableError(
                f"{name} cannot run here. {detail}", error.next_step
            ) from error
        if endpoint.state is EndpointState.STARTING:
            raise ModelNotReadyError(
                f"{name} is still loading.", retry_after_seconds=ASK_AGAIN_SECONDS
            )
        if endpoint.state is not EndpointState.READY:
            raise ModelNotAvailableError(
                f"{name} did not start. {endpoint.reason or 'The model server has stopped.'}",
                endpoint.next_step or "Look at the list of model servers, then try again.",
            )
        # `serving` writes the time of a server for real users itself, split between its lines.
        live = endpoint.purpose is serving.Purpose.PRODUCTION
        return _local_target(plan, endpoint, None if live else self._here())

    def _check_version(self, model: ModelEntry, version_id: str) -> None:
        try:
            version = self._get_versions().get(version_id)
        except (RegistryError, AppError) as error:
            detail = getattr(error, "detail", str(error))
            raise ModelNotAvailableError(detail, error.next_step) from error
        if model.id not in (version.base.model_id, version.id):
            raise RequestNotValidError(
                f"This version was not built on {model.name}.",
                "Name the base model of the version, because its licence decides.",
            )

    def _weights(self, model: ModelEntry) -> str:
        """What tells these weights apart from others with the same name."""
        try:
            return self._catalogue.local_files(model.id).weights_digest
        except CatalogueError:
            return model.revision or model.id


def _local_target(plan: Plan, endpoint: Endpoint, gpus: Gpus | None) -> Target:
    limits = [n for n in (endpoint.context_tokens, plan.model.context_length.value) if n]
    return Target(
        title="The model server on this computer",
        address=Address(
            id=endpoint.id,
            base_url=endpoint.base_url,
            key=endpoint.api_key,
            service=OpenAiService(
                counts_with=_COUNTS_WITH.get(endpoint.engine, ""), switches_reasoning=True
            ),
            max_parallel=LOCAL_PARALLEL,
            purpose=EgressPurpose.LOCAL_PROCESS,
        ),
        model_name=endpoint.model_name,
        path=THIS_COMPUTER,
        context_tokens=min(limits, default=None),
        gpus=gpus,
        version=plan.identity.partition(":")[2],
        is_local=True,
    )

"""What `serving` does: model servers, and later the routes of the model lines."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

import httpx
from sqlalchemy import delete, select

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute, ComputeError, Gpu, GpuVendor, PackKind
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.serving import (
    Endpoint,
    EndpointState,
    ModelRef,
    NoRollbackError,
    Purpose,
    RequestRecord,
    Route,
    Serving,
    ServingError,
    ServingStats,
    Switch,
    SwitchNotFoundError,
)
from nx_engine.core import artifacts, db, host, registry
from nx_engine.core.types import utc_now
from nx_engine.modules.serving.chats import Chats
from nx_engine.modules.serving.controller import Controller
from nx_engine.modules.serving.conversion import Converter, Precision, Sessions
from nx_engine.modules.serving.door import Door
from nx_engine.modules.serving.engines import Launcher
from nx_engine.modules.serving.llama_cpp import LlamaCpp, free_port
from nx_engine.modules.serving.models import ProcessRow
from nx_engine.modules.serving.sizes import Plan
from nx_engine.modules.serving.sources import Sources
from nx_engine.modules.serving.vllm import Vllm

log = logging.getLogger(__name__)


def create() -> ServingService:
    """Return the implementation of this module's contract. The registry calls this once."""
    # Bound to this workspace, because servers are watched in the background.
    database = db.current()
    folder = host.workspace().folder / "serving"

    def compute() -> Compute:
        return registry.get(Compute)

    def security() -> Security:
        return registry.get(Security)

    def client() -> httpx.Client:
        return security().egress.client(EgressPurpose.LOCAL_PROCESS)

    processes = SavedProcesses(database.session, database.read_session, compute)
    converter = Converter(compute, database.session, database.read_session, folder / "models")
    launcher = Launcher(compute, client, processes, folder / "logs", free_port)
    llama_cpp = LlamaCpp(compute, converter, launcher)
    vllm = Vllm(compute, client, launcher, folder / "vllm")
    controller = Controller(
        lambda plan, gpu: vllm if fits_vllm(compute(), plan, gpu) else llama_cpp,
        Sources(
            lambda: registry.get(Catalogue),
            lambda: registry.get(Registry),
            artifacts.open,
            folder / "models",
        ),
        Door(lambda: security().egress.async_client(EgressPurpose.LOCAL_PROCESS)),
        compute,
        utc_now,
    )

    def tidy() -> None:
        converter.clean_up()
        vllm.clean_up()

    return ServingService(controller, tidy, processes, security)


def fits_vllm(compute: Compute, plan: Plan, gpu: Gpu | None) -> bool:
    """vLLM is used where its pack is installed and the whole model fits into the GPU."""
    if gpu is None or gpu.vendor is not GpuVendor.NVIDIA or not plan.on_gpu:
        return False
    if plan.precision is not Precision.FULL:
        return False
    try:
        compute.require_pack(PackKind.GPU_SERVER)
    except ComputeError:
        return False
    return True


def start() -> None:
    """The engine calls this when the workspace is open."""
    service().open()


def stop() -> None:
    """The engine calls this before the workspace closes."""
    service().close()


class SavedProcesses:
    """The model servers that run, on the disk, because they can outlive the engine."""

    def __init__(
        self, session: Sessions, read_session: Sessions, compute: Callable[[], Compute]
    ) -> None:
        self._session = session
        self._read_session = read_session
        self._compute = compute

    def add(self, key: str) -> None:
        with self._session() as session:
            session.merge(ProcessRow(key=key, started_at=utc_now()))

    def remove(self, key: str) -> None:
        with self._session() as session:
            session.execute(delete(ProcessRow).where(ProcessRow.key == key))

    def from_before(self) -> list[str]:
        with self._read_session() as session:
            return list(session.scalars(select(ProcessRow.key)))

    def end_forgotten(self, keys: Sequence[str]) -> None:
        """Nobody has the key of a server from before, so it would only use memory."""
        for key in keys:
            found = self._compute().find_program(key)
            if found is None or found.end():
                self.remove(key)
                if found:
                    log.warning("A model server from before was still running. It was ended.")


class ServingService:
    """The parts of this module behind one contract."""

    def __init__(
        self,
        controller: Controller,
        clean_up: Callable[[], None],
        processes: SavedProcesses,
        security: Callable[[], Security],
    ) -> None:
        self._controller = controller
        self._clean_up = clean_up
        self._processes = processes
        self._security = security
        self.chats = Chats(
            self,
            llm=lambda: registry.get(Llm),
            versions=lambda: registry.get(Registry),
            catalogue=lambda: registry.get(Catalogue),
            compute=lambda: registry.get(Compute),
            datasets=lambda: registry.get(Datasets),
            security=security,
        )

    def open(self) -> None:
        keys = self._processes.from_before()  # Read now, before a new one is added.

        self._clean_up()

        def tidy() -> None:
            try:
                self._processes.end_forgotten(keys)
            except Exception:
                log.exception("A model server from before could not be ended.")

        threading.Thread(target=tidy, name="serving-clean-up", daemon=True).start()

    def close(self) -> None:
        self.chats.end()
        self._controller.close()

    # --- model servers ---

    def start(self, model_ref: ModelRef, purpose: Purpose) -> Endpoint:
        if purpose is Purpose.EVALUATION and (of_chat := self.chats.server_for(model_ref)):
            return self._controller.get(of_chat)
        before = {endpoint.id for endpoint in self._controller.endpoints()}
        endpoint = self._controller.start(model_ref, purpose)
        if endpoint.id not in before:
            self._note("serving.model_started", endpoint)
        return endpoint

    def wait_until_ready(self, endpoint_id: str, timeout: timedelta | None = None) -> Endpoint:
        return self._controller.wait_until_ready(endpoint_id, timeout)

    def stop(self, endpoint_id: str) -> Endpoint:
        before = self._controller.get(endpoint_id)
        stopped = self._controller.stop(endpoint_id)
        if before.state is not EndpointState.STOPPED:
            self._note("serving.model_stopped", stopped)
        return stopped

    def get(self, endpoint_id: str) -> Endpoint:
        return self._controller.get(endpoint_id)

    def endpoints(self, *, line_id: str | None = None) -> Sequence[Endpoint]:
        found = self._controller.endpoints()
        return [e for e in found if line_id is None or e.line_id == line_id]

    def _note(self, action: str, endpoint: Endpoint) -> None:
        self._security().audit.record(
            action,
            "model_server",
            endpoint.id,
            {
                "version_id": endpoint.model.version_id,
                "base_model_id": endpoint.model.base_model_id,
                "purpose": endpoint.purpose.value,
                "engine": endpoint.engine.value,
                "precision": endpoint.precision,
            },
        )

    # --- routes: E15.7 (#139) ---

    def switch(
        self,
        line_id: str,
        version_id: str,
        *,
        allow_break: bool = False,
        reason: str | None = None,
    ) -> Switch:
        raise ServingError("Switching between versions is not built yet.")

    def rollback(self, line_id: str, *, reason: str | None = None) -> Switch:
        raise NoRollbackError("There is no earlier version of this model line.")

    def get_switch(self, switch_id: str) -> Switch:
        raise SwitchNotFoundError(f"There is no switch with the ID {switch_id}.")

    def route(self, line_id: str) -> Route | None:
        return None

    def routes(self) -> Sequence[Route]:
        return ()

    # --- figures: E15.8 (#140) ---

    def record_request(self, record: RequestRecord) -> None:
        raise ServingError("Figures are not kept yet.")

    def stats(self, version_id: str, since: datetime, until: datetime) -> ServingStats:
        return ServingStats(
            version_id=version_id,
            since=since,
            until=until,
            requests=0,
            errors=0,
            cancelled=0,
            first_token=None,
            total=None,
            output_tokens_per_second=None,
            requests_per_minute=0,
            gpu_use_percent=None,
        )


def service() -> ServingService:
    """The one instance, for the routes of this module."""
    found = registry.get(Serving)
    assert isinstance(found, ServingService)
    return found

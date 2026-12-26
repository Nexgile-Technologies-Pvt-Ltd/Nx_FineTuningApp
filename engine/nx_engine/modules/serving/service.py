"""What `serving` does: model servers, the test chat, and the live version of each line."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

import httpx
from sqlalchemy import delete, select

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute, ComputeError, Gpu, GpuVendor, PackKind
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import (
    TOPIC_FILES_DELETED,
    TOPIC_HOLD_CHANGED,
    TOPIC_STATUS_CHANGED,
    TOPIC_VERSION_DAMAGED,
    Registry,
)
from nx_engine.contracts.router import Router, RouterError
from nx_engine.contracts.security import THE_APP, Actor, EgressPurpose, Security
from nx_engine.contracts.serving import (
    Endpoint,
    EndpointState,
    Engine,
    ModelRef,
    NotSupportedError,
    OutsideCopy,
    Purpose,
    RequestRecord,
    Route,
    Serving,
    ServingError,
    ServingStats,
    Switch,
)
from nx_engine.core import artifacts, db, events, host, registry
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.core.types import utc_now
from nx_engine.modules.serving import build_job, health
from nx_engine.modules.serving.builds import Builds
from nx_engine.modules.serving.chats import Chats
from nx_engine.modules.serving.controller import STOP_SECONDS, Controller
from nx_engine.modules.serving.conversion import Converter, Precision, Sessions
from nx_engine.modules.serving.copies import CopiesView
from nx_engine.modules.serving.door import Door
from nx_engine.modules.serving.engines import Launcher, ServerEngine
from nx_engine.modules.serving.figures import HERE, Figures, percentiles
from nx_engine.modules.serving.forms import Forms
from nx_engine.modules.serving.gpu_time import Meter
from nx_engine.modules.serving.guard.asking import SmallModels
from nx_engine.modules.serving.guard.keeper import Keeper, Watch
from nx_engine.modules.serving.guard.saved import SavedGuardrails
from nx_engine.modules.serving.lines import Lines
from nx_engine.modules.serving.llama_cpp import LlamaCpp, free_port
from nx_engine.modules.serving.models import ProcessRow
from nx_engine.modules.serving.outside import job as outside_job
from nx_engine.modules.serving.outside.opening import open_place
from nx_engine.modules.serving.outside.places import Places
from nx_engine.modules.serving.outside.service import OutsideCopies
from nx_engine.modules.serving.readable import Readable
from nx_engine.modules.serving.scale_rules import ScaleRules
from nx_engine.modules.serving.sizes import Plan
from nx_engine.modules.serving.sources import Sources
from nx_engine.modules.serving.vllm import Vllm

log = logging.getLogger(__name__)

SERVER_KEY = "security.server_key"
"""With `locked`: the customer took the key of the team server back, or gave it again."""
LOCK_PATIENCE = 60.0
"""Seconds until this module ends what `security` has not ended (proposed)."""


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
    readable = Readable(lambda: security().files)
    models = folder / "models"
    converter = Converter(compute, database.session, database.read_session, models, readable)
    launcher = Launcher(compute, client, processes, folder / "logs", free_port)
    llama_cpp = LlamaCpp(compute, client, converter, launcher)
    vllm = Vllm(compute, client, launcher, folder / "vllm")
    made: list[ServingService] = []

    def watch(line_id: str, version_id: str, request_id: str | None) -> Watch | None:
        return made[0].guardrails.watch(line_id, version_id, request_id)

    def lines_of(endpoint: Endpoint) -> Sequence[str]:
        return made[0].lines_of(endpoint)

    def note(action: str, endpoint: Endpoint) -> None:
        made[0].note(action, endpoint, THE_APP)

    scale_rules = ScaleRules(
        database.session,
        database.read_session,
        projects=lambda: registry.get(Projects),
        security=security,
        cost=lambda: registry.get(Cost),
        pricing=lambda: registry.get(Pricing),
        publish=events.publish,
        clock=utc_now,
    )
    meter = Meter(
        lambda time: registry.get(Cost).record_gpu_time(time), scale_rules.gpu_name, utc_now
    )

    forms = Forms(database.session, database.read_session, utc_now)
    sources = Sources(
        lambda: registry.get(Catalogue),
        lambda: registry.get(Registry),
        artifacts.open,
        models,
        forms.of,
    )

    def engine_for(plan: Plan, gpu: Gpu | None) -> Engine:
        return Engine.VLLM if fits_vllm(compute(), plan, gpu) else Engine.LLAMA_CPP

    def choose_engine(plan: Plan, gpu: Gpu | None, bound: Engine | None) -> ServerEngine:
        if bound is Engine.VLLM and engine_for(plan, gpu) is not Engine.VLLM:
            raise NotSupportedError(
                "This version was tested on the model server for GPU servers, and that one does "
                "not run here now. Another model server could answer differently.",
                next_step="Install the add-on pack for GPU servers, or make a smaller build of "
                "this version. The build gets its own tests.",
            )
        return vllm if (bound or engine_for(plan, gpu)) is Engine.VLLM else llama_cpp

    door = Door(lambda: security().egress.async_client(EgressPurpose.LOCAL_PROCESS), watch=watch)
    controller = Controller(
        choose_engine,
        sources,
        door,
        compute,
        utc_now,
        rules=scale_rules,
        meter=meter,
        lines_of=lines_of,
        note=note,
        answers=forms.answers,
    )
    builds = Builds(
        controller,
        forms,
        sources,
        versions=lambda: registry.get(Registry),
        evaluation=lambda: registry.get(Evaluation),
        projects=lambda: registry.get(Projects),
        security=security,
        compute=compute,
        submit=build_job.submit,
        engine_for=engine_for,
        check=lambda endpoint: health.check(client, endpoint),
        measure=lambda endpoint: health.measure(client, endpoint),
        clock=utc_now,
    )

    def tidy() -> None:
        converter.clean_up(artifacts.exists)
        vllm.clean_up()

    def forget(digests: Collection[str] | None) -> None:
        if digests is None:
            vllm.forget(None)
            converter.forget_trained()
            return
        # A build has the same files as its original. The last one of both takes them along.
        gone = [digest for digest in digests if not artifacts.exists(digest)]
        vllm.forget(gone)
        converter.forget(gone)

    def lines(servers: ServingService) -> Lines:
        return Lines(
            servers,
            session=database.session,
            read_session=database.read_session,
            versions=lambda: registry.get(Registry),
            projects=lambda: registry.get(Projects),
            security=security,
            publish=events.publish,
            check=lambda endpoint: health.check(client, controller.for_own_question(endpoint)),
            clock=utc_now,
            builds=forms.builds,
            outside=outside.count,
        )

    figures = Figures(
        database.session,
        database.read_session,
        busy=controller.gpus_at_work,
        gpu_use=lambda gpu_id: compute().gpu_use(gpu_id),
        clock=utc_now,
        elsewhere=lambda: outside.live().keys(),
    )
    outside = OutsideCopies(
        door,
        sources,
        forms,
        Places(database.session, database.read_session, security, utc_now),
        lambda place: open_place(place, security(), compute),
        folder / "outside",
        session=database.session,
        read_session=database.read_session,
        versions=lambda: registry.get(Registry),
        catalogue=lambda: registry.get(Catalogue),
        projects=lambda: registry.get(Projects),
        security=security,
        pricing=lambda: registry.get(Pricing),
        cost=lambda: registry.get(Cost),
        guardrails=lambda: made[0].guardrails,
        gets_questions=_gets_questions,
        served=figures.served,
        submit=outside_job.submit,
        publish=events.publish,
        clock=utc_now,
    )

    def guardrails(servers: ServingService) -> Keeper:
        saved = SavedGuardrails(
            database.session,
            database.read_session,
            projects=lambda: registry.get(Projects),
            security=security,
            clock=utc_now,
        )
        asks = SmallModels(
            lambda: registry.get(Llm), lambda model_id: servers.guardrails.server_of(model_id)
        )
        return Keeper(saved, asks, servers, utc_now, elsewhere=lambda: outside.live().values())

    service = ServingService(
        controller,
        tidy,
        forget,
        processes,
        security,
        lines,
        figures,
        guardrails,
        forms=forms,
        builds=builds,
        scale_rules=scale_rules,
        meter=meter,
        outside=outside,
        lock_unused=converter.lock_unused,
    )
    made.append(service)
    return service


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
    found = service()
    registry.get(Projects).register(found.lines)
    found.open()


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
        forget: Callable[[Collection[str] | None], None],
        processes: SavedProcesses,
        security: Callable[[], Security],
        lines: Callable[[ServingService], Lines],
        figures: Figures,
        guardrails: Callable[[ServingService], Keeper],
        *,
        forms: Forms,
        builds: Builds,
        scale_rules: ScaleRules,
        meter: Meter,
        outside: OutsideCopies,
        lock_unused: Callable[[], None],
    ) -> None:
        self._controller = controller
        self._clean_up = clean_up
        self._lock_unused = lock_unused
        """Weights of the user that no model server reads are not left readable."""
        self._forget = forget
        """Deletes what was made from these files of versions. None means: from all versions."""
        self._stop_listening: Callable[[], None] | None = None
        self._stop_looking: Callable[[], None] | None = None
        self._is_locked = False
        self._processes = processes
        self._security = security
        self.figures = figures
        self._forms = forms
        self.builds = builds
        self.scale_rules = scale_rules
        self._meter = meter
        self.outside = outside
        self.guardrails = guardrails(self)
        self.lines = lines(self)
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
        self.lines.forget_unfinished()
        self.figures.open()
        self.scale_rules.open()
        self.guardrails.open()
        self.outside.open()

        def begin() -> None:
            try:
                self._processes.end_forgotten(keys)
            except Exception:
                log.exception("A model server from before could not be ended.")
            try:
                self._lock_unused()  # Those servers have read the files.
            except Exception:
                log.exception("Models from before could not be locked.")
            try:
                self.lines.bring_back()  # Now the memory of the old servers is free.
            except Exception:
                log.exception("The live versions could not be started.")

        threading.Thread(target=begin, name="serving-start", daemon=True).start()
        self._stop_listening = events.subscribe([TOPIC_FILES_DELETED, SERVER_KEY], self._heard)
        self._stop_looking = events.subscribe(
            [TOPIC_STATUS_CHANGED, TOPIC_VERSION_DAMAGED, TOPIC_HOLD_CHANGED], self._look_outside
        )

    def close(self) -> None:
        for stop in (self._stop_listening, self._stop_looking):
            if stop:
                stop()
        self.outside.close()
        self.lines.close()
        self.chats.end()
        self._controller.close()
        self.guardrails.close()
        self.figures.close()

    def _heard(self, found: Sequence[events.Event]) -> None:
        def work() -> None:
            for event in found:
                try:
                    if event.topic == TOPIC_FILES_DELETED:
                        self.files_deleted(str(event.data["id"]), event.data["digests"])
                    else:
                        self._is_locked = bool(event.data.get("locked"))
                        self.outside.lock(self._is_locked)
                        if self._is_locked:
                            self.key_is_locked()
                except Exception:
                    log.exception("What a version left behind could not be deleted.")

        # Ending a model server takes seconds, and others wait for their events.
        threading.Thread(target=work, name="serving-forgets", daemon=True).start()

    def _look_outside(self, _: Sequence[events.Event]) -> None:
        """A version that was taken back answers nobody at other places either."""
        threading.Thread(
            target=self.outside.review, name="serving-outside-review", daemon=True
        ).start()

    def files_deleted(self, version_id: str, digests: Collection[str]) -> None:
        """Somebody deleted the weights of a version. No copy of them stays, neither in the
        memory nor on the disk, nor at another place."""
        self.outside.files_deleted(version_id)
        reason = "The files of this version were deleted."
        for route in self.lines.routes():
            if route.version_id == version_id:
                self.lines.take_down(route.line_id, reason=reason)
        for endpoint in self._controller.endpoints(with_trials=True):
            if endpoint.model.version_id == version_id:
                self.end(endpoint.id, reason)
        self._forget(digests)

    def key_is_locked(self, patience: float = LOCK_PATIENCE) -> None:
        """The customer took the key of the team server back (NFR-11). `security` takes every
        model out of use, and remembers which ones. Here go the open chats, and after the models
        the copies that a model server reads."""
        self.chats.end()
        until = time.monotonic() + patience
        while self._controller.endpoints() and time.monotonic() < until:
            time.sleep(0.2)
            if not self._is_locked:
                return
        for endpoint in self._controller.endpoints(with_trials=True):
            self._controller.stop(endpoint.id, "The key of this server is locked.")
        self._forget(None)

    # --- model servers ---

    def start(self, model_ref: ModelRef, purpose: Purpose) -> Endpoint:
        awake = {
            endpoint.id
            for endpoint in self._controller.endpoints()
            if endpoint.state is not EndpointState.SLEEPING
        }
        endpoint = self._controller.start(model_ref, purpose)
        if endpoint.id not in awake:
            self.note("serving.model_started", endpoint)
            if purpose is Purpose.PRODUCTION:
                self.figures.served(endpoint)
                self.guardrails.look_soon()
        return endpoint

    def wait_until_ready(self, endpoint_id: str, timeout: timedelta | None = None) -> Endpoint:
        return self._controller.wait_until_ready(endpoint_id, timeout)

    def stop(self, endpoint_id: str) -> Endpoint:
        if self.lines.is_live(endpoint_id):
            raise ServingError(
                "This model answers real users, so it cannot just be stopped.",
                next_step="Switch the model line to another version, or take the line down.",
            )
        return self.end(endpoint_id, "The model server was stopped.")

    def end(self, endpoint_id: str, reason: str, *, patience: float = STOP_SECONDS) -> Endpoint:
        """Like `stop`, also for a version that is live."""
        before = self._controller.get(endpoint_id)
        stopped = self._controller.stop(endpoint_id, reason, patience=patience)
        if before.state is not EndpointState.STOPPED:
            self.note("serving.model_stopped", stopped)
            if stopped.purpose is Purpose.PRODUCTION:
                self.guardrails.look_soon()
        return stopped

    def get(self, endpoint_id: str) -> Endpoint:
        return self._controller.get(endpoint_id)

    def endpoints(self, *, line_id: str | None = None) -> Sequence[Endpoint]:
        found = self._controller.endpoints()
        return [e for e in found if line_id is None or e.line_id == line_id]

    def open_requests(self, endpoint_id: str) -> int:
        return self._controller.open_requests(endpoint_id)

    def memory_of(self, endpoint_id: str) -> int:
        return self._controller.memory_of(endpoint_id)

    def unlike_tests(self, endpoint_id: str) -> str | None:
        """The same weights calculate with tiny differences on other hardware, and at another
        speed. A new version of the add-on pack can make a slightly different file from them.
        That is no reason to stop, but people should know it."""
        try:
            placed = self._controller.placed(endpoint_id)
        except ComputeError:
            return None
        version_id = placed.endpoint.model.version_id if placed else None
        known = self._forms.known(version_id) if version_id else None
        if placed is None or known is None or known.tested_on is None:
            return None
        others = [device for device in placed.devices if device != known.tested_on]
        found = []
        if others:
            found.append(f"It was tested on {known.tested_on} and runs on {' and '.join(others)}.")
        if known.tested_with != placed.files:
            found.append("The app has made its files again since its tests, with another result.")
        if not found:
            return None
        return " ".join([*found, "A few answers can differ, and so can the speed."])

    def wait_for_guardrails(self, line_id: str) -> None:
        self.guardrails.wait_until_ready(line_id)

    def copies_of(self, endpoint_id: str) -> tuple[Gpu | None, CopiesView] | None:
        """The GPU of the first server and the others. None when no server runs for it."""
        return self._controller.copies_of(endpoint_id)

    def lines_of(self, endpoint: Endpoint) -> Sequence[str]:
        """Those that pay for this model. A small model works for the lines that ask it."""
        if endpoint.purpose is Purpose.GUARDRAIL and endpoint.model.base_model_id:
            return self.guardrails.lines_of(endpoint.model.base_model_id)
        return [endpoint.line_id] if endpoint.line_id else []

    def note(self, action: str, endpoint: Endpoint, actor: Actor | None = None) -> None:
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
            actor=actor,
        )

    # --- the live version of each line ---

    def switch(
        self,
        line_id: str,
        version_id: str,
        *,
        allow_break: bool = False,
        reason: str | None = None,
    ) -> Switch:
        return self.lines.switch(line_id, version_id, allow_break=allow_break, reason=reason)

    def rollback(self, line_id: str, *, reason: str | None = None) -> Switch:
        return self.lines.rollback(line_id, reason=reason)

    def take_down(self, line_id: str, *, reason: str | None = None) -> None:
        self.lines.take_down(line_id, reason=reason)

    def get_switch(self, switch_id: str) -> Switch:
        return self.lines.get_switch(switch_id)

    def route(self, line_id: str) -> Route | None:
        return self.lines.route(line_id)

    def routes(self) -> Sequence[Route]:
        return self.lines.routes()

    def outside_copies(self, *, line_id: str | None = None) -> Sequence[OutsideCopy]:
        return self.outside.copies(line_id)

    # --- figures ---

    def record_request(self, record: RequestRecord) -> None:
        self.figures.record(record)
        tokens = (record.input_tokens or 0) + (record.output_tokens or 0)
        self._meter.used(record.endpoint_id, tokens)

    def stats(
        self, version_id: str, since: datetime, until: datetime, *, by: str | None = None
    ) -> ServingStats:
        """`by` as in `Figures.stats`. The guardrails work here for the copies too, and note only
        the version. So one copy alone has no times of the guardrails."""
        found = self.figures.stats(version_id, since, until, by=by)
        if by not in (None, HERE):
            return found
        first, total = self.guardrails.saved.times(version_id, since, until)
        return replace(
            found,
            guardrails_first=percentiles(first),
            guardrails_total=percentiles(total),
        )


def _gets_questions(copy_id: str) -> bool:
    """Whether an agent or a policy of the router uses this copy now."""
    try:
        return not registry.get(Router).target_use(f"copy:{copy_id}").can_stop
    except (RouterError, ModuleNotAvailableError):
        return False  # It does not know this copy, so nobody can use it.


def service() -> ServingService:
    """The one instance, for the routes of this module."""
    found = registry.get(Serving)
    assert isinstance(found, ServingService)
    return found

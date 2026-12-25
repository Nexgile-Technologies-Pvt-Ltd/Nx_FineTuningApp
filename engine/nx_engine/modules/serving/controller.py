"""Starts, watches and ends the model servers. Only this file loads adapters (SRV-3).

All endpoints with the same weights share one server: a base model with several adapters
(SRV-2). vLLM takes a new adapter while it runs. llama.cpp takes adapters only at its start.
There, a new adapter gets a new server beside the old one, and when that answers, the door
leads everybody there. If the new server does not start, the old one was never touched.

Each group of endpoints has a thread of its own, which does all the slow work.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from nx_engine.contracts.compute import Compute, ComputeError, Gpu
from nx_engine.contracts.serving import (
    Endpoint,
    EndpointNotFoundError,
    EndpointState,
    Engine,
    ModelRef,
    NotEnoughMemoryError,
    Purpose,
    ServingError,
    StartFailedError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.serving import sizes
from nx_engine.modules.serving.conversion import CancelledError
from nx_engine.modules.serving.door import Door, Entrance
from nx_engine.modules.serving.engines import (
    IsCancelled,
    Load,
    LoadedAdapter,
    LoadedModel,
    RunningServer,
    ServerEngine,
)
from nx_engine.modules.serving.sources import Source, Sources

log = logging.getLogger(__name__)

IDLE = timedelta(minutes=30)
"""After this, a model for a test makes room (proposed). A live one never does."""
CRASHES = 3
"""So many times within CRASH_WINDOW, a server starts again by itself (proposed)."""
CRASH_WINDOW = 600.0
HEALTH_EVERY = 5.0
DEAF_SECONDS = 60.0
"""A server that did not answer for so long is ended and started again (proposed)."""
DRAIN_SECONDS = 600.0
"""How long an answer may still take on a server that was replaced (proposed)."""
STOP_SECONDS = 5.0
"""How long `stop` waits for answers that are running."""
KEPT = 200
"""Stopped endpoints that `get` still knows."""

_OPEN = (EndpointState.STARTING, EndpointState.READY)
_FOR_USERS = (Purpose.PRODUCTION, Purpose.GUARDRAIL)
"""Without the small model of the guardrails, the live one could not answer either."""


@dataclass(slots=True, eq=False)
class _Member:
    """One endpoint."""

    source: Source
    purpose: Purpose
    entrance: Entrance
    engine: Engine
    created_at: datetime
    state: EndpointState = EndpointState.STARTING
    step: str | None = "Waiting for its turn"
    ready_at: datetime | None = None
    restarts: int = 0
    reason: str | None = None
    next_step: str | None = None

    @property
    def id(self) -> str:
        return self.entrance.id

    @property
    def adapter(self) -> str | None:
        return self.source.adapter.digest if self.source.adapter else None


@dataclass(slots=True, eq=False)
class _Group:
    """The endpoints that share a server."""

    engine: ServerEngine
    plan: sizes.Plan
    gpu_id: str | None = None
    """The GPU that it runs on, or None for the processor."""
    members: list[_Member] = field(default_factory=list)
    server: RunningServer | None = None
    retiring: list[tuple[RunningServer, float]] = field(default_factory=list)
    """Servers that were replaced and still write answers, with the time they end."""
    model: LoadedModel | None = None
    adapters: dict[str, LoadedAdapter] = field(default_factory=dict)
    one_by_one: bool = False
    """A load of several new adapters failed. Now each is tried alone."""
    crashes: deque[float] = field(default_factory=deque)
    last_healthy: float = 0.0
    last_look: float = 0.0

    @property
    def bytes(self) -> int:
        adapters = {m.adapter: m.source.adapter_bytes for m in self.members}
        return self.plan.bytes + sum(adapters.values())


def _live(source: Source, purpose: Purpose) -> tuple[str, str] | None:
    if purpose is not Purpose.PRODUCTION or not source.line_id or not source.ref.version_id:
        return None
    return source.line_id, source.ref.version_id


type ChooseEngine = Callable[[sizes.Plan, Gpu | None], ServerEngine]


class Controller:
    def __init__(
        self,
        choose_engine: ChooseEngine,
        sources: Sources,
        door: Door,
        compute: Callable[[], Compute],
        clock: Callable[[], datetime],
        *,
        idle: timedelta = IDLE,
        look_every: float = 0.25,
    ) -> None:
        self._choose_engine = choose_engine
        self._sources = sources
        self._door = door
        self._compute = compute
        self._clock = clock
        self._idle = idle
        self._look_every = look_every
        self._members: dict[str, _Member] = {}
        self._groups: dict[str, _Group] = {}
        self._changed = threading.Condition()
        """Guards everything above. Nothing slow happens while it is held."""
        self._one_start = threading.Lock()
        self._closing = False

    # --- what the service calls ---

    def start(self, ref: ModelRef, purpose: Purpose) -> Endpoint:
        """Check everything that can be checked before loading, and return at once."""
        with self._one_start:
            if found := self._running(ref, purpose):
                return found
            source = self._sources.find(ref, purpose)
            try:
                report = self._compute().probe(refresh=True)
            except ComputeError as error:
                raise ServingError(error.detail, next_step=error.next_step) from None
            with self._changed:
                if self._closing:
                    raise ServingError("The app is closing.", next_step="Start the app again.")
                group = self._groups.get(source.weights_digest)
                plan = (
                    group.plan
                    if group
                    else sizes.choose(source.shape, report.machine, report.chosen_gpu)
                )
                engine = group.engine if group else self._choose_engine(plan, report.chosen_gpu)
                free = sizes.free(plan, report.machine, report.chosen_gpu)
                self._check_memory(source, plan, group, free)
                member = _Member(
                    source=source,
                    purpose=purpose,
                    entrance=Entrance(
                        id=new_id(), model_name=source.name, live=_live(source, purpose)
                    ),
                    engine=engine.engine,
                    created_at=self._clock(),
                )
                self._door.open(member.entrance)
                self._remember(member)
                if group is None:
                    gpu = report.chosen_gpu if plan.on_gpu else None
                    group = _Group(engine, plan, gpu.id if gpu else None)
                    self._groups[source.weights_digest] = group
                    group.members.append(member)
                    threading.Thread(
                        target=self._look_after,
                        args=(source.weights_digest, group),
                        name="model-server",
                        daemon=True,
                    ).start()
                else:
                    group.members.append(member)
                self._changed.notify_all()
                return self._describe(member)

    def get(self, endpoint_id: str) -> Endpoint:
        with self._changed:
            return self._describe(self._find(endpoint_id))

    def endpoints(self) -> Sequence[Endpoint]:
        with self._changed:
            shown = [m for m in self._members.values() if m.state is not EndpointState.STOPPED]
            return [self._describe(member) for member in reversed(shown)]

    def wait_until_ready(self, endpoint_id: str, timeout: timedelta | None) -> Endpoint:
        with self._changed:
            member = self._find(endpoint_id)
            self._changed.wait_for(
                lambda: member.state is not EndpointState.STARTING,
                timeout.total_seconds() if timeout is not None else None,
            )
            if member.state is EndpointState.READY:
                return self._describe(member)
            if member.state is EndpointState.STARTING:
                raise StartFailedError(
                    "The model is still loading.",
                    next_step="Wait a little longer. A large model needs some minutes.",
                )
            raise StartFailedError(
                member.reason or "The model server was stopped.", next_step=member.next_step
            )

    def open_requests(self, endpoint_id: str) -> int:
        """Answers that are being written, or wait for their turn."""
        with self._changed:
            return self._find(endpoint_id).entrance.open_requests

    def for_own_question(self, endpoint: Endpoint) -> Endpoint:
        """The same endpoint with the key for a question that no guardrail reads."""
        with self._changed:
            return replace(endpoint, api_key=self._find(endpoint.id).entrance.own_key)

    def memory_of(self, endpoint_id: str) -> int:
        """What its server uses. Others can share it."""
        with self._changed:
            group = self._groups.get(self._find(endpoint_id).source.weights_digest)
            return group.bytes if group else 0

    def gpus_at_work(self) -> list[tuple[str, str | None]]:
        """Each version that answers real users now, with its GPU."""
        with self._changed:
            return [
                (member.source.ref.version_id, group.gpu_id)
                for group in self._groups.values()
                for member in group.members
                if member.source.ref.version_id is not None
                and member.purpose is Purpose.PRODUCTION
                and member.state is EndpointState.READY
            ]

    def stop(
        self,
        endpoint_id: str,
        reason: str = "The model server was stopped.",
        *,
        patience: float = STOP_SECONDS,
    ) -> Endpoint:
        """Take no new requests, let the running answers finish for so many seconds, then
        free the memory."""
        with self._changed:
            member = self._find(endpoint_id)
            if member.state is EndpointState.FAILED:
                member.state = EndpointState.STOPPED
                self._changed.notify_all()
            if member.state is EndpointState.STOPPED:
                return self._describe(member)
            member.state, member.step = EndpointState.DRAINING, None
            member.reason = reason
            self._door.close(member.entrance, reason)
        until = time.monotonic() + patience
        while member.entrance.open_requests and time.monotonic() < until:
            time.sleep(0.02)
        with self._changed:
            group = self._groups.get(member.source.weights_digest)
            if group and member in group.members:
                group.members.remove(member)
            self._changed.notify_all()
            if group and not group.members:
                # The thread of the group ends the server. Then the memory is free.
                key = member.source.weights_digest
                self._changed.wait_for(lambda: self._groups.get(key) is not group, 30)
            member.state = EndpointState.STOPPED
            self._changed.notify_all()
            return self._describe(member)

    def close(self) -> None:
        """The app is closing, so every server ends."""
        with self._changed:
            self._closing = True
            for group in self._groups.values():
                group.members.clear()
            for member in self._members.values():
                if member.state is not EndpointState.FAILED:
                    member.state, member.step = EndpointState.STOPPED, None
                    member.reason = "The app was closed."
            self._changed.notify_all()
            self._changed.wait_for(lambda: not self._groups, 30)
        self._door.stop()

    # --- parts of `start` ---

    def _running(self, ref: ModelRef, purpose: Purpose) -> Endpoint | None:
        with self._changed:
            for member in self._members.values():
                if member.source.ref != ref or member.purpose is not purpose:
                    continue
                if member.state in _OPEN:
                    member.entrance.last_used = time.monotonic()
                    return self._describe(member)
                if member.state is EndpointState.FAILED:
                    member.state = EndpointState.STOPPED  # The new try takes its place.
            return None

    def _check_memory(
        self, source: Source, plan: sizes.Plan, group: _Group | None, free: int | None
    ) -> None:
        """Refuse before anything is loaded. What is still loading is not in `free` yet."""
        if free is None:
            return
        digest = source.adapter.digest if source.adapter else None
        if group and (digest is None or any(m.adapter == digest for m in group.members)):
            return  # It is loaded already, or on its way.
        if group and group.engine.adds_adapters:
            return  # That memory is there from the start of the server. See also `_load`.
        loading = sum(g.bytes for g in self._groups.values() if g.server is None and g is not group)
        free = max(0, free - loading)
        size = (group.bytes if group else plan.bytes) + source.adapter_bytes
        if size <= free:
            return
        if group:
            if any(m.purpose in _FOR_USERS for m in group.members):
                raise NotEnoughMemoryError(
                    f"One more adapter needs {sizes.text(size)} of free memory for a moment, "
                    f"and {sizes.text(free)} is free. The model that answers real users keeps "
                    "running.",
                    missing_bytes=size - free,
                )
            if size <= free + (group.bytes if group.server else 0):
                return  # The old server ends first. Its requests wait for the new one.
        raise NotEnoughMemoryError(
            f"This model needs {sizes.text(size)} of memory, and {sizes.text(free)} is free.",
            next_step="Stop another model or a training run, or close other programs.",
            missing_bytes=size - free,
        )

    def _remember(self, member: _Member) -> None:
        self._members[member.id] = member
        stopped = [m for m in self._members.values() if m.state is EndpointState.STOPPED]
        for old in stopped[:-KEPT]:
            del self._members[old.id]
            self._door.forget(old.id)

    def _find(self, endpoint_id: str) -> _Member:
        try:
            return self._members[endpoint_id]
        except KeyError:
            raise EndpointNotFoundError(
                f"There is no model server with the ID {endpoint_id}."
            ) from None

    def _describe(self, member: _Member) -> Endpoint:
        group = self._groups.get(member.source.weights_digest)
        plan = group.plan if group else None
        return Endpoint(
            id=member.id,
            model=member.source.ref,
            purpose=member.purpose,
            engine=member.engine,
            state=member.state,
            base_url=self._door.address(member.id),
            model_name=member.entrance.model_name,
            api_key=member.entrance.key,
            created_at=member.created_at,
            ready_at=member.ready_at,
            line_id=member.source.line_id,
            context_tokens=plan.context_tokens if plan else None,
            memory_bytes=group.bytes if group else None,
            precision=plan.precision.value if plan else None,
            step=member.step,
            restarts=member.restarts,
            reason=member.reason,
            next_step=member.next_step,
        )

    # --- the thread of a group ---

    def _look_after(self, key: str, group: _Group) -> None:
        try:
            while True:
                with self._changed:
                    if not group.members:
                        break
                try:
                    self._step(group)
                except CancelledError:
                    continue
        except Exception:
            log.exception("The care for a model server broke off.")
            with self._changed:
                self._fail(group, list(group.members), ServingError("Something went wrong."))
        finally:
            for server, _ in group.retiring:
                server.end()
            if group.server:
                group.server.end()
            if group.model:
                group.engine.let_go(group.model)
            with self._changed:
                # An endpoint could have come in while the server was ending.
                late = list(group.members)
                if self._groups.get(key) is group:
                    del self._groups[key]
                if late and not self._closing:
                    again = _Group(group.engine, group.plan, group.gpu_id, late)
                    self._groups[key] = again
                    threading.Thread(
                        target=self._look_after, args=(key, again), name="model-server", daemon=True
                    ).start()
                self._changed.notify_all()

    def _step(self, group: _Group) -> None:
        self._end_replaced(group)
        server = group.server
        if server is not None and not self._is_well(group, server):
            self._crashed(group, server)
            return
        self._stop_idle(group)
        with self._changed:
            members = list(group.members)
            loaded = server.adapters if server else frozenset()
            missing = [m for m in members if m.adapter is not None and m.adapter not in loaded]
        if members and (server is None or missing):
            self._load(group, members)
            return
        with self._changed:
            for member in members:
                if member.state is EndpointState.STARTING:
                    self._let_in(group, member)
            seen = len(group.members)
            self._changed.wait_for(
                lambda: len(group.members) != seen or self._closing, self._look_every
            )

    def _let_in(self, group: _Group, member: _Member) -> None:
        """The server answers for this endpoint now."""
        if group.server and member.state in _OPEN and member in group.members:
            self._door.lead_to(member.entrance, group.server.upstream, member.adapter)
            member.state, member.step = EndpointState.READY, None
            member.ready_at = member.ready_at or self._clock()
            member.reason = member.next_step = None
            self._changed.notify_all()

    # --- loading ---

    def _load(self, group: _Group, members: list[_Member]) -> None:
        old = group.server
        proven = [m for m in members if m.adapter is None or (old and m.adapter in old.adapters)]
        new = [m for m in members if m not in proven]
        tried = {m.adapter for m in new[:1]} if group.one_by_one else {m.adapter for m in new}
        members = proven + [m for m in new if m.adapter in tried]

        def is_cancelled() -> bool:
            return not any(m in group.members for m in members)

        members = self._prepare(group, members, is_cancelled)
        if not members or group.model is None:
            return
        if old and self._added(group, old, members):
            return
        digests = {m.adapter for m in members if m.adapter is not None}
        load = Load(
            model=group.model,
            adapters=tuple(group.adapters[d] for d in sorted(digests)),
            context_tokens=group.plan.context_tokens,
            slots=group.plan.slots,
            cache_bytes=group.plan.cache_bytes,
            on_gpu=group.plan.on_gpu,
        )
        if old and not self._has_room_beside(group):
            if any(m.purpose in _FOR_USERS for m in proven):
                text = "There is not enough memory for a second model server beside the one "
                text += "that answers real users. That one keeps running."
                with self._changed:
                    self._fail(group, [m for m in members if m in new], NotEnoughMemoryError(text))
                return
            self._make_room(group, old)
        self._say(members, "Loading the model")
        try:
            server = group.engine.start(load, is_cancelled)
        except ServingError as error:
            self._could_not_load(group, members, error)
            return
        with self._changed:
            replaced, group.server = group.server, server
            group.one_by_one = False
            group.last_healthy = group.last_look = time.monotonic()
            for member in members:
                self._let_in(group, member)
            if replaced:
                group.retiring.append((replaced, time.monotonic() + DRAIN_SECONDS))
        log.info("A model server is ready, with %d adapters.", len(load.adapters))

    def _prepare(
        self, group: _Group, members: list[_Member], is_cancelled: IsCancelled
    ) -> list[_Member]:
        """Make the files that this kind of server reads, or check those from before. One bad
        adapter stops only itself."""
        self._say(members, "Preparing the model")
        source = members[0].source
        try:
            group.model = group.engine.prepare_model(
                source.weights_digest, source.weights, group.plan.precision, is_cancelled
            )
        except ServingError as error:
            with self._changed:
                self._fail(group, members, error)
            return []
        good = []
        for member in members:
            adapter = member.source.adapter
            try:
                if adapter:
                    group.adapters[adapter.digest] = group.engine.prepare_adapter(
                        adapter, source.weights, is_cancelled
                    )
                good.append(member)
            except ServingError as error:
                with self._changed:
                    self._fail(group, [member], error)
        return good

    def _added(self, group: _Group, server: RunningServer, members: list[_Member]) -> bool:
        """True when the server that runs has taken every new adapter, or refused it."""
        for member in members:
            if member.adapter is None or member.adapter in server.adapters:
                continue
            try:
                if not server.add(group.adapters[member.adapter]):
                    return False
            except ServingError as error:
                with self._changed:
                    self._fail(group, [member], error)
        return True

    def _has_room_beside(self, group: _Group) -> bool:
        try:
            report = self._compute().probe(refresh=True)
        except ComputeError:
            return False
        free = sizes.free(group.plan, report.machine, report.chosen_gpu)
        return free is None or free >= group.bytes

    def _make_room(self, group: _Group, old: RunningServer) -> None:
        """End the old server first. Requests wait at the door until the new one is there.
        This never happens to a model that answers real users."""
        with self._changed:
            for member in group.members:
                self._door.lead_to(member.entrance, None, None)
        until = time.monotonic() + DRAIN_SECONDS
        while old.upstream.open_requests and time.monotonic() < until and old.is_running():
            time.sleep(self._look_every)
        old.end()
        with self._changed:
            group.server = None
            for member in group.members:
                if member.state is EndpointState.READY:
                    member.state, member.step = EndpointState.STARTING, "Loading the model"

    def _could_not_load(self, group: _Group, members: list[_Member], error: ServingError) -> None:
        """Blame what is new. What ran before is loaded again, or is still running."""
        with self._changed:
            new = [m for m in members if m.adapter is not None and m.ready_at is None]
            if len({m.adapter for m in new}) > 1:
                group.one_by_one = True  # One of them is at fault. Find out which.
                return
            self._fail(group, new or members, error)

    def _fail(self, group: _Group, members: Sequence[_Member], error: ServingError) -> None:
        for member in members:
            if member in group.members:
                group.members.remove(member)
            if member.state in _OPEN:
                member.state, member.step = EndpointState.FAILED, None
                member.reason, member.next_step = error.detail, error.next_step
                self._door.close(member.entrance, error.detail)
        self._changed.notify_all()

    def _say(self, members: Sequence[_Member], step: str) -> None:
        with self._changed:
            for member in members:
                if member.state is EndpointState.STARTING:
                    member.step = step

    # --- watching ---

    def _is_well(self, group: _Group, server: RunningServer) -> bool:
        if not server.is_running():
            return False
        now = time.monotonic()
        if now - group.last_look >= HEALTH_EVERY:
            group.last_look = now
            if server.is_healthy():
                group.last_healthy = time.monotonic()
        return now - group.last_healthy < DEAF_SECONDS

    def _crashed(self, group: _Group, server: RunningServer) -> None:
        reason = server.why()
        server.end()
        now = time.monotonic()
        with self._changed:
            group.server = None
            while group.crashes and now - group.crashes[0] > CRASH_WINDOW:
                group.crashes.popleft()
            group.crashes.append(now)
            if len(group.crashes) > CRASHES:
                error = StartFailedError(
                    f"The model server stopped {len(group.crashes)} times within 10 minutes. "
                    f"The last reason: {reason.detail}",
                    next_step=reason.next_step,
                )
                self._fail(group, list(group.members), error)
                return
            for member in group.members:
                self._door.lead_to(member.entrance, None, None)
                member.restarts += 1
                member.state, member.step = EndpointState.STARTING, "Starting again after a stop"
            self._changed.notify_all()
        log.warning("A model server stopped by itself. It starts again.")

    def _stop_idle(self, group: _Group) -> None:
        now = time.monotonic()
        for member in list(group.members):
            entrance = member.entrance
            if (
                member.purpose not in _FOR_USERS
                and member.state is EndpointState.READY
                and not entrance.open_requests
                and now - entrance.last_used > self._idle.total_seconds()
            ):
                minutes = int(self._idle.total_seconds() // 60)
                reason = f"Stopped, because nobody used it for {minutes} minutes."
                with self._changed:
                    group.members.remove(member)
                    member.state, member.reason = EndpointState.STOPPED, reason
                    member.next_step = "Start it again when you need it."
                    self._door.close(entrance, reason)
                    self._changed.notify_all()

    def _end_replaced(self, group: _Group) -> None:
        for old in list(group.retiring):
            server, until = old
            if not server.upstream.open_requests or time.monotonic() > until:
                server.end()
                group.retiring.remove(old)

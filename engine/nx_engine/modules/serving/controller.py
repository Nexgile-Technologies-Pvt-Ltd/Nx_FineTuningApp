"""Starts, watches and ends the model servers. Only this file loads adapters (SRV-3).

All endpoints with the same weights share one server: a base model with several adapters
(SRV-2). vLLM takes a new adapter while it runs. llama.cpp takes adapters only at its start.
There, a new adapter gets a new server beside the old one, and when that answers, the door
leads everybody there. If the new server does not start, the old one was never touched.

A model with many questions gets more servers, each on a GPU of its own (`copies.py`). One
for a test that nobody uses goes to sleep, and wakes with the next request.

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

from nx_engine.contracts.compute import Compute, ComputeError, Gpu, Machine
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
from nx_engine.modules.serving.copies import (
    Blocked,
    BlockedBy,
    Copies,
    CopiesView,
    Copy,
    NoRules,
    Rules,
)
from nx_engine.modules.serving.door import Door, Entrance, Upstream
from nx_engine.modules.serving.engines import (
    Health,
    IsCancelled,
    Load,
    LoadedAdapter,
    LoadedModel,
    RunningServer,
    ServerEngine,
)
from nx_engine.modules.serving.forms import Form, Placed
from nx_engine.modules.serving.gpu_time import Held, Meter
from nx_engine.modules.serving.scaling import Pace
from nx_engine.modules.serving.sources import Source, Sources
from nx_engine.modules.serving.turns import Signals, Turns

log = logging.getLogger(__name__)

IDLE = timedelta(minutes=30)
"""After this, a model for a test goes to sleep (proposed). A live one never does."""
CRASHES = 3
"""So many times within CRASH_WINDOW, a server starts again by itself (proposed)."""
CRASH_WINDOW = 600.0
DRAIN_SECONDS = 600.0
"""How long an answer may still take on a server that was replaced (proposed)."""
STOP_SECONDS = 5.0
"""How long `stop` waits for answers that are running."""
ENDING_SECONDS = 5.0
"""How long a start waits for a load that is just ending."""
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
    is_trial: bool = False
    """Only the one who started it knows of it, see `try_out`."""
    is_other_form: bool = False
    is_noted: bool = False
    """The form that it answers in was noted, see `forms.py`."""
    key: str = ""
    """Of its group."""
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
class _Old:
    """A server that takes no new questions, and still writes answers."""

    server: RunningServer
    until: float
    gpu: Gpu | None
    held: Held | None


@dataclass(slots=True, eq=False)
class _Group:
    """The endpoints that share a server, or several with the same adapters."""

    engine: ServerEngine
    plan: sizes.Plan
    gpu: Gpu | None = None
    """The one that the first server runs on, or None for the processor."""
    members: list[_Member] = field(default_factory=list)
    server: RunningServer | None = None
    turns: Turns[Upstream] = field(default_factory=Turns)
    copies: Copies = field(init=False)
    retiring: list[_Old] = field(default_factory=list)
    model: LoadedModel | None = None
    adapters: dict[str, LoadedAdapter] = field(default_factory=dict)
    prepared: list[LoadedModel | LoadedAdapter] = field(default_factory=list)
    """All that the engine has ever given for it. It gets them back at the end."""
    is_over: bool = False
    """Its servers have ended, so the memory is free. Only its files are being locked."""
    one_by_one: bool = False
    """A load of several new adapters failed. Now each is tried alone."""
    crashes: deque[float] = field(default_factory=deque)
    health: Health = field(default_factory=Health)
    held: dict[RunningServer, Held] = field(default_factory=dict)
    """The servers on a GPU whose time goes to the ledger."""
    lines: dict[str, tuple[str, ...]] | None = None
    """The lines that keep it running, each with its endpoints. None until somebody looked."""
    counted: float = field(default_factory=time.monotonic)

    @property
    def bytes(self) -> int:
        adapters = {m.adapter: m.source.adapter_bytes for m in self.members}
        return self.plan.bytes + sum(adapters.values())

    @property
    def servers(self) -> list[RunningServer]:
        """All that answer now."""
        copies = [copy.server for copy in self.copies.ready if copy.server]
        return ([self.server] if self.server else []) + copies

    @property
    def gpu_ids(self) -> set[str]:
        """Those that a server holds, or will hold when it has loaded."""
        old = {it.gpu.id for it in self.retiring if it.gpu}
        return ({self.gpu.id} if self.gpu else set()) | self.copies.gpu_ids | old

    @property
    def live_lines(self) -> list[str]:
        """Those whose real users it answers."""
        return sorted({m.entrance.live[0] for m in self.members if m.entrance.live})


def _live(source: Source, purpose: Purpose) -> tuple[str, str] | None:
    if purpose is not Purpose.PRODUCTION or not source.line_id or not source.ref.version_id:
        return None
    return source.line_id, source.ref.version_id


type ChooseEngine = Callable[[sizes.Plan, Gpu | None, Engine | None], ServerEngine]
"""The last one is the engine that a version is bound to. Raises NotSupportedError without it."""
type LinesOf = Callable[[Endpoint], Sequence[str]]
"""The model lines that an endpoint runs for."""
type Note = Callable[[str, Endpoint], None]
"""For the activity log: what the app did with an endpoint by itself."""
type Answers = Callable[[Placed], None]
"""A version is about to give its first answer from this server."""


def _own_line(endpoint: Endpoint) -> Sequence[str]:
    return [endpoint.line_id] if endpoint.line_id else []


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
        rules: Rules | None = None,
        pace: Pace | None = None,
        meter: Meter | None = None,
        lines_of: LinesOf = _own_line,
        note: Note = lambda action, endpoint: None,
        answers: Answers = lambda placed: None,
    ) -> None:
        self._choose_engine = choose_engine
        self._sources = sources
        self._door = door
        self._compute = compute
        self._clock = clock
        self._idle = idle
        self._look_every = look_every
        self._rules = rules or NoRules()
        self._pace = pace or Pace()
        self._meter = meter
        self._lines_of = lines_of
        self._note = note
        self._answers = answers
        door.on_call = self._called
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
            known = self._known(ref, purpose)
            if known and known.state in _OPEN:
                return self.get(known.id)
            source = self._sources.find(ref, purpose)
            return self._join(known or self._new(source, purpose), source)

    def try_out(self, ref: ModelRef, form: Form | None = None) -> Endpoint:
        """Load a version for a moment, in this form or in its own. Nobody else sees or uses
        this server, and the form of the version stays as it is."""
        with self._one_start:
            source = self._sources.find(ref, Purpose.EVALUATION)
            member = self._new(source, Purpose.EVALUATION)
            member.is_trial, member.is_other_form = True, form is not None
            return self._join(member, replace(source, form=form) if form else source)

    def _new(self, source: Source, purpose: Purpose) -> _Member:
        return _Member(
            source=source,
            purpose=purpose,
            entrance=Entrance(id=new_id(), model_name=source.name, live=_live(source, purpose)),
            engine=Engine.LLAMA_CPP,
            created_at=self._clock(),
        )

    def _join(self, member: _Member, source: Source) -> Endpoint:
        """It gets a server, or joins those that have the same weights."""
        with self._changed:
            # A load that failed or was stopped gives its memory back in a moment. It would
            # still count as loading.
            self._changed.wait_for(
                lambda: all(g.members or g.server or g.is_over for g in self._groups.values()),
                ENDING_SECONDS,
            )
        try:
            report = self._compute().probe(refresh=True)
        except ComputeError as error:
            raise ServingError(error.detail, next_step=error.next_step) from None
        bound = source.form
        plan = sizes.choose(
            source.shape,
            report.machine,
            report.chosen_gpu,
            only=bound.precision if bound else None,
        )
        engine = self._choose_engine(plan, report.chosen_gpu, bound.engine if bound else None)
        form = Form(engine.engine, plan.precision)
        with self._changed:
            if self._closing:
                raise ServingError("The app is closing.", next_step="Start the app again.")
            # The same weights in another form are another server.
            key = f"{source.weights_digest} {form.key}"
            if group := self._groups.get(key):
                plan, engine = group.plan, group.engine
            free = sizes.free(plan, report.machine, report.chosen_gpu)
            self._check_memory(source, plan, None if group and group.is_over else group, free)
            member.source, member.engine, member.key = source, engine.engine, key
            member.is_noted = False
            member.state, member.step = EndpointState.STARTING, "Waiting for its turn"
            member.ready_at = member.reason = member.next_step = None
            member.entrance.last_used = time.monotonic()
            if member.id not in self._members:
                self._door.open(member.entrance)
                self._remember(member)
            if group is None:
                gpu = report.chosen_gpu if plan.on_gpu else None
                self._begin(key, _Group(engine, plan, gpu, [member]))
            else:
                group.members.append(member)
            self._changed.notify_all()
            return self._describe(member)

    def _begin(self, key: str, group: _Group) -> None:
        group.copies = Copies(_Host(self, group), self._rules, self._pace)
        self._groups[key] = group
        threading.Thread(
            target=self._look_after, args=(key, group), name="model-server", daemon=True
        ).start()

    # --- asleep, and awake again ---

    def _called(self, endpoint_id: str) -> None:
        """Somebody asks an endpoint that is asleep. The door calls this, so be quick."""
        member = self._members.get(endpoint_id)
        if member and member.state is EndpointState.SLEEPING and not self._one_start.locked():
            threading.Thread(
                target=self._wake, args=(member,), name="model-wakes", daemon=True
            ).start()

    def _wake(self, member: _Member) -> None:
        with self._one_start:
            if member.state is not EndpointState.SLEEPING:
                return
            try:
                found = self._join(member, self._sources.find(member.source.ref, member.purpose))
            except ServingError as error:
                # It stays asleep, and the next request tries again. The caller gets the reason.
                member.reason, member.next_step = error.detail, error.next_step
                member.entrance.problem = error.detail
                return
            except Exception:
                log.exception("A model that was asleep could not start.")
                member.entrance.problem = "Something went wrong."
                return
        self._note("serving.model_started", found)

    def get(self, endpoint_id: str) -> Endpoint:
        with self._changed:
            return self._describe(self._find(endpoint_id))

    def endpoints(self, *, with_trials: bool = False) -> Sequence[Endpoint]:
        with self._changed:
            shown = [
                m
                for m in self._members.values()
                if m.state is not EndpointState.STOPPED and (with_trials or not m.is_trial)
            ]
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
            group = self._group_of(self._find(endpoint_id))
            return group.bytes if group else 0

    def gpus_at_work(self) -> list[tuple[str, str | None]]:
        """Each version that answers real users now, with each of its GPUs."""
        with self._changed:
            return [
                (member.source.ref.version_id, gpu_id)
                for group in self._groups.values()
                for gpu_id in self._gpus_of(group)
                for member in group.members
                if member.source.ref.version_id is not None
                and member.purpose is Purpose.PRODUCTION
                and member.state is EndpointState.READY
            ]

    @staticmethod
    def _gpus_of(group: _Group) -> list[str | None]:
        return [group.gpu.id if group.gpu else None, *(copy.gpu.id for copy in group.copies.ready)]

    def copies_of(self, endpoint_id: str) -> tuple[Gpu | None, CopiesView] | None:
        """The GPU of its first server, and what is known about the others. None without a
        server."""
        with self._changed:
            group = self._group_of(self._find(endpoint_id))
            return (group.gpu, group.copies.view()) if group and group.server else None

    def placed(self, endpoint_id: str) -> Placed | None:
        """Where it runs, and what it was made with. None without a server."""
        with self._changed:
            member = self._find(endpoint_id)
            group = self._group_of(member)
            if group is None or group.server is None:
                return None
            gpus = [group.gpu, *(copy.gpu for copy in group.copies.ready)]
        return self._placed(group, member, gpus)

    def _placed(self, group: _Group, member: _Member, gpus: Sequence[Gpu | None]) -> Placed:
        machine = self._compute().probe().machine
        with self._changed:
            model, adapter = group.model, group.adapters.get(member.adapter or "")
            made = {
                "tool": model.made_with if model else None,
                "model_sha256": model.sha256 if model else None,
                "adapter_sha256": adapter.sha256 if adapter else None,
            }
            return Placed(
                endpoint=self._describe(member),
                form=Form(group.engine.engine, group.plan.precision),
                is_trial=member.is_trial,
                is_other_form=member.is_other_form,
                devices=tuple(dict.fromkeys(device_name(machine, gpu) for gpu in gpus)),
                memory_bytes=group.plan.bytes + member.source.adapter_bytes,
                made={name: value for name, value in made.items() if value},
            )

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
            if member.state in (EndpointState.FAILED, EndpointState.SLEEPING):
                member.state, member.reason = EndpointState.STOPPED, reason
                self._door.close(member.entrance, reason)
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
            group = self._groups.get(member.key)
            if group and member in group.members:
                group.members.remove(member)
            self._changed.notify_all()
            if group and not group.members:
                # The thread of the group ends the server. Then the memory is free.
                self._changed.wait_for(
                    lambda: group.is_over or self._groups.get(member.key) is not group, 30
                )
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

    def _free_gpu(self, group: _Group) -> Gpu | Blocked:
        """One that no program uses. Training runs use the one that the user has chosen, so a
        copy leaves that one alone."""
        first = group.gpu
        if first is None:
            return Blocked(
                by=BlockedBy.NO_GPU,
                reason="This model runs on the processor, and only GPUs can share its work.",
                next_step="Use a computer with several GPUs, or a smaller model.",
            )
        try:
            report = self._compute().probe(refresh=True)
        except ComputeError as error:
            return Blocked(by=BlockedBy.NO_GPU, reason=error.detail, next_step=error.next_step)
        with self._changed:
            groups = [it for it in self._groups.values() if not it.is_over]
            taken = {gpu_id for other in groups for gpu_id in other.gpu_ids}
        if report.chosen_gpu:
            taken.add(report.chosen_gpu.id)
        others = [gpu for gpu in report.machine.gpus if gpu.id not in taken]
        for gpu in others:
            room = (gpu.memory_total_bytes or 0) * sizes.GPU_SHARE
            is_free = gpu.memory_free_bytes is None or gpu.memory_free_bytes >= room
            if gpu.can_serve and gpu.vendor is first.vendor and is_free and room >= group.bytes:
                return gpu
        reason = "No other GPU of this computer is free."
        if len(report.machine.gpus) < 2:
            reason = "This computer has only one GPU."
        return Blocked(
            by=BlockedBy.NO_GPU,
            reason=reason,
            next_step="Stop another model or a training run on another GPU, or add a GPU.",
        )

    # --- parts of `start` ---

    def _known(self, ref: ModelRef, purpose: Purpose) -> _Member | None:
        """One that runs or is asleep."""
        with self._changed:
            for member in self._members.values():
                if member.source.ref != ref or member.purpose is not purpose or member.is_trial:
                    continue
                if member.state in (*_OPEN, EndpointState.SLEEPING):
                    member.entrance.last_used = time.monotonic()
                    return member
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
        others = [g for g in self._groups.values() if g is not group and not g.is_over]
        loading = sum(g.bytes for g in others if g.server is None)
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

    def _group_of(self, member: _Member) -> _Group | None:
        group = self._groups.get(member.key)
        return group if group and member in group.members else None

    def _describe(self, member: _Member) -> Endpoint:
        group = self._group_of(member)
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
            servers=max(1, len(group.servers)) if group else 1,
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
            self._door.change(group.turns, ())
            group.copies.end()
            for old in group.retiring:
                old.server.end()
            for server in group.servers:
                server.end()
            self._count(group)
            with self._changed:
                group.is_over = True
                self._changed.notify_all()
            group.engine.let_go(group.prepared)
            with self._changed:
                # An endpoint could have come in while the server was ending.
                late = list(group.members)
                if self._groups.get(key) is group:
                    del self._groups[key]
                if late and not self._closing:
                    self._begin(key, _Group(group.engine, group.plan, group.gpu, late))
                self._changed.notify_all()

    def _step(self, group: _Group) -> None:
        self._end_replaced(group)
        server = group.server
        if server is not None and not group.health.is_good(server):
            self._crashed(group, server)
            return
        self._stop_idle(group)
        self._count_when_due(group)
        with self._changed:
            members = list(group.members)
            loaded = server.adapters if server else frozenset()
            missing = [m for m in members if m.adapter is not None and m.adapter not in loaded]
        if members and (server is None or missing):
            self._load(group, members)
            return
        self._note_forms(group, members, group.gpu)
        with self._changed:
            for member in members:
                if member.state is EndpointState.STARTING:
                    self._let_in(group, member)
            live_lines = group.live_lines
        if server is not None:
            group.copies.share(server.adapters, lambda copy: self._catch_up(group, copy))
            wish = group.copies.step(live_lines)
            for member in members:
                limit = wish.limit_seconds if wish and member.entrance.live else None
                member.entrance.most_wait = limit
        with self._changed:
            seen = len(group.members)
            self._changed.wait_for(
                lambda: len(group.members) != seen or self._closing, self._look_every
            )

    def _note_forms(self, group: _Group, members: list[_Member], gpu: Gpu | None) -> None:
        """Before anybody gets an answer: a version keeps the form of its first one."""
        for member in members:
            if member.is_noted or member.state is not EndpointState.STARTING:
                continue
            member.is_noted = True
            try:
                self._answers(self._placed(group, member, [gpu]))
            except Exception:
                log.exception("The form of a version could not be noted.")

    def _let_in(self, group: _Group, member: _Member) -> None:
        """The server answers for this endpoint now."""
        if group.server and member.state in _OPEN and member in group.members:
            self._door.lead_to(member.entrance, group.turns, member.adapter)
            if member.state is not EndpointState.READY:
                member.entrance.last_used = time.monotonic()  # Loading is no idle time.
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
        load = self._load_of(group, {m.adapter for m in members if m.adapter is not None})
        if old and not self._has_room_beside(group):
            if any(m.purpose in _FOR_USERS for m in proven):
                text = "There is not enough memory for a second model server beside the one "
                text += "that answers real users. That one keeps running."
                with self._changed:
                    self._fail(group, [m for m in members if m in new], NotEnoughMemoryError(text))
                return
            self._make_room(group, old)
        self._say(members, "Loading the model")
        gpu = self._chosen_gpu(group)
        since, began = self._clock(), time.monotonic()
        try:
            server = group.engine.start(load, is_cancelled)
        except ServingError as error:
            self._could_not_load(group, members, error)
            return
        if gpu and self._meter:
            group.held[server] = self._meter.begin(gpu, server.upstream.work, since, began)
        self._note_forms(group, members, gpu)
        with self._changed:
            replaced, group.server = group.server, server
            group.one_by_one = False
            group.health = Health()
            self._lead(group)
            for member in members:
                self._let_in(group, member)
            if replaced:
                self._retire(group, replaced, group.gpu)
            group.gpu = gpu
        log.info("A model server is ready, with %d adapters.", len(load.adapters))

    @staticmethod
    def _load_of(group: _Group, digests: set[str], only_on: Gpu | None = None) -> Load:
        assert group.model is not None
        return Load(
            model=group.model,
            adapters=tuple(group.adapters[d] for d in sorted(digests)),
            context_tokens=group.plan.context_tokens,
            slots=group.plan.slots,
            cache_bytes=group.plan.cache_bytes,
            on_gpu=group.plan.on_gpu,
            only_on=only_on,
        )

    def _chosen_gpu(self, group: _Group) -> Gpu | None:
        """Where the first server starts. The user can have chosen another one meanwhile."""
        if not group.plan.on_gpu:
            return None
        try:
            return self._compute().probe().chosen_gpu or group.gpu
        except ComputeError:
            return group.gpu

    def _lead(self, group: _Group) -> None:
        """Requests go to the servers that answer now."""
        self._door.change(group.turns, [server.upstream for server in group.servers])

    @staticmethod
    def _retire(group: _Group, server: RunningServer, gpu: Gpu | None) -> None:
        until = time.monotonic() + DRAIN_SECONDS
        group.retiring.append(_Old(server, until, gpu, group.held.pop(server, None)))

    @staticmethod
    def _catch_up(group: _Group, server: RunningServer) -> bool:
        """A copy gets the adapters that came after it. False when that needs a new server."""
        assert group.server
        missing = sorted(group.server.adapters - server.adapters)
        return all(server.add(group.adapters[digest]) for digest in missing)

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
            group.prepared.append(group.model)
        except ServingError as error:
            with self._changed:
                self._fail(group, members, error)
            return []
        good = []
        for member in members:
            adapter = member.source.adapter
            try:
                if adapter:
                    made = group.engine.prepare_adapter(adapter, source.weights, is_cancelled)
                    group.adapters[adapter.digest] = made
                    group.prepared.append(made)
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
        self._door.change(group.turns, ())
        until = time.monotonic() + DRAIN_SECONDS
        while old.upstream.running and time.monotonic() < until and old.is_running():
            time.sleep(self._look_every)
        self._end(group, old)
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

    def _crashed(self, group: _Group, server: RunningServer) -> None:
        reason = server.why()
        self._end(group, server)
        now = time.monotonic()
        with self._changed:
            group.server = None
            if copy := group.copies.promote():
                group.server, group.gpu, group.health = copy.server, copy.gpu, copy.health
                self._lead(group)
                log.warning("A model server stopped by itself. The others go on.")
                return
            self._lead(group)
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
                and not member.is_trial
                and member.state is EndpointState.READY
                and not entrance.open_requests
                and now - entrance.last_used > self._idle.total_seconds()
            ):
                minutes = int(self._idle.total_seconds() // 60)
                with self._changed:
                    group.members.remove(member)
                    member.state, member.step = EndpointState.SLEEPING, None
                    member.reason = f"Nobody used it for {minutes} minutes, so its memory is free."
                    member.next_step = "The next question starts it again."
                    entrance.is_asleep, entrance.turns = True, None
                    self._changed.notify_all()
                    asleep = self._describe(member)
                self._note("serving.model_stopped", asleep)

    def _end_replaced(self, group: _Group) -> None:
        for old in list(group.retiring):
            if not old.server.upstream.running or time.monotonic() > old.until:
                old.server.end()
                self._count(group)
                group.retiring.remove(old)

    # --- the time of its GPUs ---

    def _count_when_due(self, group: _Group) -> None:
        if self._meter is None or not group.plan.on_gpu:
            return
        lines = self._lines(group)
        if group.lines is None:
            group.lines = lines  # The loading belongs to them too.
        if lines != group.lines or time.monotonic() - group.counted >= self._meter.every:
            self._count(group)
            group.lines = lines

    def _end(self, group: _Group, server: RunningServer) -> None:
        server.end()
        self._count(group)
        group.held.pop(server, None)

    def _count(self, group: _Group) -> None:
        """For the lines that it ran for until now."""
        group.counted = time.monotonic()
        if self._meter is None or not (group.held or group.retiring):
            return
        old = [it.held for it in group.retiring if it.held]
        lines = group.lines if group.lines is not None else self._lines(group)
        ids = [i for found in lines.values() for i in found] or [m.id for m in group.members]
        source = min(ids, default="a model server")
        self._meter.count([*group.held.values(), *old], lines, source)

    def _lines(self, group: _Group) -> dict[str, tuple[str, ...]]:
        """Those with real users, if there are any. What a test needs beside them is little."""
        with self._changed:
            for_users = [m for m in group.members if m.purpose in _FOR_USERS]
            endpoints = [self._describe(m) for m in for_users or group.members]
        found: dict[str, list[str]] = {}
        for endpoint in endpoints:
            for line_id in self._lines_of(endpoint):
                found.setdefault(line_id, []).append(endpoint.id)
        return {line_id: tuple(sorted(ids)) for line_id, ids in found.items()}


def device_name(machine: Machine, gpu: Gpu | None) -> str:
    """The same words for the same hardware."""
    if gpu is None:
        return machine.processor or "The processor"
    size = gpu.memory_total_bytes
    return f"{gpu.name}, {round(size / sizes.GB)} GB" if size else gpu.name


class _Host:
    """What the copies of a group need from it."""

    def __init__(self, controller: Controller, group: _Group) -> None:
        self._controller = controller
        self._group = group

    def start_on(self, gpu: Gpu, is_cancelled: IsCancelled) -> RunningServer:
        group, meter = self._group, self._controller._meter
        first = group.server
        if first is None or group.model is None:
            raise CancelledError
        since, began = self.now(), time.monotonic()
        load = self._controller._load_of(group, set(first.adapters), gpu)
        server = group.engine.start(load, is_cancelled)
        if meter:
            group.held[server] = meter.begin(gpu, server.upstream.work, since, began)
        return server

    def free_gpu(self) -> Gpu | Blocked:
        return self._controller._free_gpu(self._group)

    def signals(self, seconds: float) -> Signals:
        return self._group.turns.signals(seconds)

    def now(self) -> datetime:
        return self._controller._clock()

    def lead(self) -> None:
        self._controller._lead(self._group)

    def retire(self, copy: Copy) -> None:
        assert copy.server
        self._controller._retire(self._group, copy.server, copy.gpu)

    def end(self, copy: Copy) -> None:
        assert copy.server
        self._controller._end(self._group, copy.server)

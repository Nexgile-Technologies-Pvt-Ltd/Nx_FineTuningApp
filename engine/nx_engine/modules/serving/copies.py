"""The other servers of a model, each on a GPU of its own (SRV-6).

`scaling.py` says when one more is needed. This file finds a GPU, starts the server beside the
others and lets it answer, or says why that is not possible. A copy that is not needed any more
takes no new questions, and ends when it has written its last answer.

Everything is called by the thread of the group (`controller.py`), except `Copies.view`.
Only the loading has a thread of its own, because it takes minutes.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from nx_engine.contracts.compute import Gpu
from nx_engine.contracts.serving import ServingError
from nx_engine.modules.serving.conversion import CancelledError
from nx_engine.modules.serving.engines import Health, IsCancelled, RunningServer
from nx_engine.modules.serving.scaling import Judge, Need, Pace, Wish
from nx_engine.modules.serving.turns import Signals

log = logging.getLogger(__name__)


class BlockedBy(StrEnum):
    NO_GPU = "no_gpu"
    AT_MOST = "at_most"
    """As many servers as a person allows."""
    BUDGET = "budget"
    FAILED = "failed"
    """The copy did not start, or fell over."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Blocked:
    """Why there is no further server, although one is needed."""

    by: BlockedBy
    reason: str
    next_step: str


class ChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    LOST = "lost"
    BLOCKED = "blocked"
    ENOUGH = "enough"
    """It was blocked, and the servers keep up again."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Change:
    kind: ChangeKind
    servers: int
    """That answer after it."""
    why: str = ""
    gpu: str | None = None
    blocked: Blocked | None = None


class Rules(Protocol):
    """What the service knows about lines, money and people."""

    def wish(self, line_ids: Sequence[str]) -> Wish | None:
        """None when nobody has set anything for these lines."""
        ...

    def may_spend(self, line_ids: Sequence[str], gpu: Gpu) -> Blocked | None:
        """Whether the budgets allow one more hour of this GPU."""
        ...

    def happened(self, line_ids: Sequence[str], change: Change) -> None:
        """For the log of the lines, and for the people who look after them."""
        ...


class NoRules:
    """Every model has one server."""

    def wish(self, line_ids: Sequence[str]) -> Wish | None:
        return None

    def may_spend(self, line_ids: Sequence[str], gpu: Gpu) -> Blocked | None:
        return None

    def happened(self, line_ids: Sequence[str], change: Change) -> None: ...


@dataclass(slots=True, eq=False)
class Copy:
    gpu: Gpu
    asked_at: datetime
    began: float
    server: RunningServer | None = None
    health: Health = field(default_factory=Health)
    error: ServingError | None = None
    has_ended: bool = False
    """Its thread is done, with `server` or without."""
    is_unwanted: bool = False

    @property
    def is_ready(self) -> bool:
        return self.server is not None and self.has_ended


@dataclass(frozen=True, slots=True, kw_only=True)
class CopiesView:
    signals: Signals
    ready: Sequence[Copy]
    loading: Copy | None
    blocked: Blocked | None


class Host(Protocol):
    """What the copies need from the group that they belong to."""

    def start_on(self, gpu: Gpu, is_cancelled: IsCancelled) -> RunningServer:
        """The same model with the same adapters. It takes minutes."""
        ...

    def free_gpu(self) -> Gpu | Blocked: ...
    def signals(self, seconds: float) -> Signals: ...
    def now(self) -> datetime: ...

    def lead(self) -> None:
        """The list of servers that answer has changed."""
        ...

    def retire(self, copy: Copy) -> None:
        """It takes no new questions. End it when it has nothing to do."""
        ...

    def end(self, copy: Copy) -> None:
        """End its server now."""
        ...


class Copies:
    def __init__(
        self,
        host: Host,
        rules: Rules,
        pace: Pace,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._host = host
        self._rules = rules
        self._pace = pace
        self._clock = clock
        self._judge = Judge(pace)
        self._last_need = clock()
        self._why = ""
        self.ready: list[Copy] = []
        self.loading: Copy | None = None
        self.blocked: Blocked | None = None

    def view(self) -> CopiesView:
        """From any thread. It is for a screen, so a moment in between does no harm."""
        return CopiesView(
            signals=self._host.signals(self._pace.window),
            ready=tuple(self.ready),
            loading=self.loading,
            blocked=self.blocked,
        )

    @property
    def gpu_ids(self) -> set[str]:
        return {copy.gpu.id for copy in (*self.ready, self.loading) if copy}

    def step(self, line_ids: Sequence[str]) -> Wish | None:
        """One look. The first server of the group runs. Returns what the lines wish for."""
        self._collect(line_ids)
        self._look_after(line_ids)
        wish = self._rules.wish(line_ids) if line_ids else None
        if wish is None and not self.ready and not self.loading:
            self.blocked = None
            return None
        now, servers = self._clock(), 1 + len(self.ready)
        signals = self._host.signals(self._pace.window)
        verdict = self._judge.look(now, signals, servers, wish or Wish())
        if verdict.need is Need.MORE:
            self._last_need = now
            if self.loading is None:
                self._add(line_ids, wish or Wish(), servers, verdict.why)
        elif verdict.need is Need.FEWER:
            self._remove(line_ids, verdict.why)
        elif (
            self.blocked
            and verdict.need is Need.NOTHING
            and now - self._last_need > self._pace.window
        ):
            self.blocked = None
            self._tell(line_ids, ChangeKind.ENOUGH)
        return wish

    def promote(self) -> Copy | None:
        """The first server fell over. A copy takes its place, so nobody waits."""
        if not self.ready:
            return None
        self._judge.rest(self._clock(), self._pace.after_change, for_all=False)
        return self.ready.pop(0)

    def share(self, adapters: frozenset[str], load: Callable[[RunningServer], bool]) -> None:
        """Every copy gets the adapters of the first server. One that cannot take them ends, and
        a new one comes when it is needed."""
        for copy in list(self.ready):
            assert copy.server
            if adapters <= copy.server.adapters:
                continue
            try:
                if load(copy.server):
                    continue
            except ServingError as error:
                log.warning("A copy of a model did not take an adapter: %s", error.detail)
            self.ready.remove(copy)
            self._host.lead()
            self._host.retire(copy)

    def end(self) -> None:
        """The group ends. The servers are ended by whoever calls this."""
        copy, self.loading = self.loading, None
        if copy:
            copy.is_unwanted = True
            until = time.monotonic() + 30
            while not copy.has_ended and time.monotonic() < until:
                time.sleep(0.02)
            if copy.server:
                self._host.end(copy)

    # --- one more ---

    def _add(self, line_ids: Sequence[str], wish: Wish, servers: int, why: str) -> None:
        if servers >= wish.most:
            self._block(
                line_ids,
                why,
                Blocked(
                    by=BlockedBy.AT_MOST,
                    reason=f"It already has {servers} of at most {wish.most} "
                    f"{'server' if wish.most == 1 else 'servers'}.",
                    next_step="Allow more servers for this model line, or send fewer questions.",
                ),
            )
            return
        found = self._host.free_gpu()
        if isinstance(found, Blocked):
            self._block(line_ids, why, found)
            return
        if refused := self._rules.may_spend(line_ids, found):
            self._block(line_ids, why, refused)
            return
        copy = Copy(found, self._host.now(), self._clock())
        self.loading = copy
        self._why = why
        threading.Thread(
            target=self._load, args=(copy,), name="model-server-copy", daemon=True
        ).start()

    def _load(self, copy: Copy) -> None:
        try:
            copy.server = self._host.start_on(copy.gpu, lambda: copy.is_unwanted)
        except CancelledError:
            pass
        except ServingError as error:
            copy.error = error
        except Exception:
            log.exception("A copy of a model could not be started.")
            copy.error = ServingError("Something went wrong.")
        finally:
            copy.has_ended = True

    def _collect(self, line_ids: Sequence[str]) -> None:
        copy = self.loading
        if copy is None or not copy.has_ended:
            return
        self.loading = None
        if copy.server and not copy.is_unwanted:
            copy.health = Health()
            self.ready.append(copy)
            self._host.lead()
            self.blocked = None
            self._judge.rest(self._clock(), self._pace.after_change, for_all=False)
            self._tell(line_ids, ChangeKind.ADDED, self._why, copy.gpu.name)
            log.info("A model answers on one more GPU.")
        elif copy.server:
            self._host.end(copy)
        elif copy.error:
            self._trouble(line_ids, copy.error)

    def _trouble(self, line_ids: Sequence[str], error: ServingError) -> None:
        self._judge.rest(self._clock(), self._pace.after_trouble)
        self._block(
            line_ids,
            self._why,
            Blocked(by=BlockedBy.FAILED, reason=error.detail, next_step=error.next_step),
        )

    def _block(self, line_ids: Sequence[str], why: str, blocked: Blocked) -> None:
        """People are told once. The next look tries again."""
        is_news = self.blocked is None or self.blocked.by is not blocked.by
        self.blocked = blocked
        if blocked.by is not BlockedBy.FAILED:
            self._judge.rest(self._clock(), self._pace.waiting)
        if is_news:
            self._tell(line_ids, ChangeKind.BLOCKED, why, blocked=blocked)
            log.warning("A model needs one more server, and cannot get it: %s", blocked.by.value)

    # --- one less ---

    def _remove(self, line_ids: Sequence[str], why: str) -> None:
        self._judge.rest(self._clock(), self._pace.after_change)
        if self.loading:
            self.loading.is_unwanted = True
            return
        if not self.ready:
            return
        copy = self.ready.pop()
        self._host.lead()
        self._host.retire(copy)
        self._tell(line_ids, ChangeKind.REMOVED, why, copy.gpu.name)

    def _look_after(self, line_ids: Sequence[str]) -> None:
        for copy in list(self.ready):
            assert copy.server
            if copy.health.is_good(copy.server):
                continue
            why = copy.server.why()
            self.ready.remove(copy)
            self._host.lead()
            self._host.end(copy)
            self._tell(line_ids, ChangeKind.LOST, why.detail, copy.gpu.name)
            self._judge.rest(self._clock(), self._pace.after_trouble)

    def _tell(
        self,
        line_ids: Sequence[str],
        kind: ChangeKind,
        why: str = "",
        gpu: str | None = None,
        blocked: Blocked | None = None,
    ) -> None:
        try:
            self._rules.happened(
                line_ids,
                Change(kind=kind, servers=1 + len(self.ready), why=why, gpu=gpu, blocked=blocked),
            )
        except Exception:
            log.exception("Nobody could be told about the servers of a model.")

"""Live requests minute by minute, with planted failures. All numbers are made up.

``Road`` sends requests as the gateway does: the live version first, then the next models of the
policy. A model that fails five times in a row is paused, and asked by one request after each
pause. The numbers are those of gateway/nx_gateway/settings.py.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from nx_engine.contracts.monitoring import StepBackWatch
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.router import (
    Decision,
    DecisionEntry,
    Result,
    Rollout,
    RolloutStep,
    RouteRequest,
    Verdict,
)
from nx_engine.contracts.serving import (
    EndpointState,
    ModelRef,
    Purpose,
    ServingError,
    Switch,
    SwitchState,
)
from nx_engine.core.ids import new_id
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, PASSED_VERSION_ID, FakeRegistry
from nx_engine.fakes.router import CLAIMS_AGENT_ID, FakeRouter
from nx_engine.fakes.serving import FakeServing
from nx_engine.modules.monitoring.failures import NOT_ITS_FAULT

if TYPE_CHECKING:
    from .support import World

FAILED = "router.model_failed"
LOOK = 30
"""Seconds between two looks, as in the app."""


class PlayedServing(FakeServing):
    """Tells the registry which version is live, as the real one does. A switch ends at once, or
    with ``loads`` when a test calls ``finish``."""

    def __init__(self, registry: FakeRegistry, clock: Callable[[], datetime]) -> None:
        super().__init__()
        self.registry = registry
        self.clock = clock
        self.loads = False
        self.refuses: Exception | None = None
        self.asked: list[tuple[str, str | None]] = []
        """The version and the reason of each switch."""
        endpoint = self.start(ModelRef.version(LIVE_VERSION_ID), Purpose.PRODUCTION)
        self.servers[endpoint.id] = replace(endpoint, line_id=CLAIMS_LINE_ID)
        super().switch(CLAIMS_LINE_ID, LIVE_VERSION_ID)

    def switch(
        self,
        line_id: str,
        version_id: str,
        *,
        allow_break: bool = False,
        reason: str | None = None,
    ) -> Switch:
        by_rule = "had allowed this" in (reason or "")
        assert allow_break or by_rule, "nobody is there who could say yes to a short break"
        if self.refuses is not None:
            raise self.refuses
        self.asked.append((version_id, reason))
        if self.loads:
            switch = Switch(
                id=new_id(),
                line_id=line_id,
                from_version_id=None,
                to_version_id=version_id,
                is_rollback=True,
                state=SwitchState.STARTING,
                started_at=self.clock(),
            )
            self.switches[switch.id] = switch
            return switch
        switch = super().switch(line_id, version_id, allow_break=True)
        if switch.state is SwitchState.DONE:
            self._tell_registry(line_id, version_id)
        return switch

    def finish(self, reason: str | None = None) -> None:
        """The version has loaded, or it did not start."""
        for switch in list(self.switches.values()):
            if switch.state is SwitchState.STARTING:
                state = SwitchState.DONE if reason is None else SwitchState.FAILED
                self.switches[switch.id] = replace(switch, state=state, reason=reason)
                if reason is None:
                    super().switch(switch.line_id, switch.to_version_id)
                    self._tell_registry(switch.line_id, switch.to_version_id)

    def _tell_registry(self, line_id: str, version_id: str) -> None:
        live = self.registry.live(line_id)
        if live is None or live.id != version_id:
            self.registry.set_status(
                version_id,
                VersionStatus.LIVE,
                reason="Sample: switched.",
                replaces=None if live is None else live.id,
            )
            self.registry._update(version_id, status_changed_at=self.clock())

    def break_down(self, reason: str) -> None:
        """The model server of the live version stops for good."""
        route = self.lines[CLAIMS_LINE_ID]
        failed = replace(route.endpoint, state=EndpointState.FAILED, reason=reason)
        self.servers[failed.id] = failed
        self.lines[CLAIMS_LINE_ID] = replace(route, endpoint=failed)

    def lose(self) -> None:
        """Nothing runs the live version, for example because its file was changed."""
        route = self.lines.pop(CLAIMS_LINE_ID)
        self.stop(route.endpoint.id)


@dataclass
class _Breaker:
    in_a_row: int = 0
    pauses: int = 0
    until: datetime | None = None


@dataclass
class Road:
    """The requests of the agents, and the looks of the app in between."""

    world: World
    a_minute: float = 10
    bad: dict[str, tuple[float, str]] = field(default_factory=dict)
    """For a model: the share of its requests that fail, and the code of the error."""
    seconds: dict[str, float] = field(default_factory=dict)
    """How long the answers of a model take, 1 second without an entry."""
    share_of_canary: float = 0.1
    dice: random.Random = field(default_factory=lambda: random.Random(168))
    breakers: dict[str, _Breaker] = field(default_factory=dict)

    def drive(self, minutes: float, until: Callable[[], object] | None = None) -> float:
        """The minutes that passed. It ends early when ``until`` says so."""
        clock = self.world.clock
        begin = clock.now
        for _ in range(round(minutes * 60 / LOOK)):
            count = self.a_minute * LOOK / 60
            count = int(count) + (self.dice.random() < count % 1)
            start = clock.now
            for number in range(count):
                self._request(start + timedelta(seconds=LOOK * (number + 0.5) / count))
            clock.go(seconds=LOOK)
            self.world.service.step_backs.tick()
            if until is not None and until():
                break
        return (clock.now - begin).total_seconds() / 60

    def watch(self) -> StepBackWatch:
        return self.world.service.step_back(CLAIMS_LINE_ID)

    def add_canary(self) -> Rollout:
        """A new version gets a part of the traffic."""
        registry, router = self.world.registry, self.world.router
        registry.set_status(
            PASSED_VERSION_ID, VersionStatus.CANARY, reason="Try it.", traffic_percent=10
        )
        registry._update(PASSED_VERSION_ID, status_changed_at=self.world.clock.now)
        return router.start_rollout(
            "claims-triage",
            PASSED_VERSION_ID,
            reason="Try it.",
            steps=(RolloutStep(percent=10), RolloutStep(percent=100)),
            from_target_id=LIVE_VERSION_ID,
        )

    def _request(self, at: datetime) -> None:
        router = self.world.router
        request = RouteRequest(agent_id=CLAIMS_AGENT_ID, task="claims-triage")
        decision = router.decide(request)
        moves = router.list_rollouts()
        if moves and self.dice.random() < self.share_of_canary:
            new = router.targets[moves[0].to_target_id]
            first = replace(
                decision.candidates[0],
                target_id=new.id,
                target_name=new.name,
                version_id=new.version_id,
            )
            decision = replace(decision, candidates=(first, *decision.candidates))
        plan = [it for it in decision.candidates if it.verdict is not Verdict.REFUSED]
        if not plan:
            router.log(self._entry(at, decision, None, Result.REFUSED, "router.no_model_allowed"))
            return
        codes: dict[str, str] = {}
        for candidate in plan:
            code = self._ask(candidate.target_id, at, is_last=candidate is plan[-1])
            if code is None:
                break
            codes[candidate.target_id] = code
        answered = next((it.target_id for it in plan if it.target_id not in codes), None)
        after = tuple(
            replace(it, verdict=Verdict.FAILED, reason_code=codes[it.target_id])
            if it.target_id in codes
            else it
            for it in decision.candidates
        )
        last = answered or plan[-1].target_id
        result = Result.ANSWERED if not codes else Result.ANSWERED_BY_FALLBACK
        if answered is None:
            result = Result.FAILED
        error = codes[last] if answered is None else None
        router.log(self._entry(at, replace(decision, candidates=after), last, result, error))

    def _ask(self, target_id: str, at: datetime, *, is_last: bool) -> str | None:
        """The code of the error, or None for an answer."""
        breaker = self.breakers.setdefault(target_id, _Breaker())
        if breaker.until is not None and at < breaker.until and not is_last:
            return "router.model_paused"
        share, code = self.bad.get(target_id, (0.0, FAILED))
        if self.dice.random() >= share:
            self.breakers[target_id] = _Breaker()
            return None
        if code in NOT_ITS_FAULT:
            return code
        breaker.in_a_row += 1
        if breaker.in_a_row >= 5:
            breaker.pauses += 1
            breaker.until = at + timedelta(seconds=min(30 * breaker.pauses, 300))
        return code

    def _entry(
        self,
        at: datetime,
        decision: Decision,
        target_id: str | None,
        result: Result,
        error: str | None,
    ) -> DecisionEntry:
        target = None if target_id is None else self.world.router.targets[target_id]
        return DecisionEntry(
            id=new_id(),
            at=at,
            decision=replace(decision, target_id=target_id),
            result=result,
            project_id=CLAIMS_PROJECT_ID,
            line_id=None if target is None else target.line_id,
            version_id=None if target is None else target.version_id,
            kind=None if target is None else target.kind,
            error_code=error,
            total_ms=1000 * self.seconds.get(target_id or "", 1.0),
        )


def take_back_in_registry(router: FakeRouter, registry: FakeRegistry) -> None:
    """The real router tells the registry when a move was taken back."""
    take_back = router.take_back

    def both(rollout_id: str, *, reason: str) -> Rollout:
        move = take_back(rollout_id, reason=reason)
        registry.set_status(move.to_target_id, VersionStatus.CANDIDATE, reason=reason)
        return move

    router.take_back = both  # type: ignore[method-assign]


NO_ROOM = ServingError(
    "The model needs 6.1 GB, and 2.0 GB are free.", next_step="Stop another model first."
)

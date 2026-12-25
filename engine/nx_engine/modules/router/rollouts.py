"""Moving a task from one model to another in steps (RTR-6).

A step needs a person. The app itself does three things only: it starts the model server of
a new version, it puts a step on hold when the new model fails, and after the last step it
makes the new model the usual one. The gateway splits the requests, see ``nx_gateway.decide``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from nx_gateway.settings import Refusal

from nx_engine.contracts.registry import RegistryError, VersionNotFoundError, VersionStatus
from nx_engine.contracts.router import (
    RolloutConflictError,
    RolloutState,
    RolloutStep,
    RouterError,
    RouterNotFoundError,
    TargetNotAllowedError,
)
from nx_engine.contracts.security import THE_APP
from nx_engine.contracts.serving import (
    EndpointState,
    ModelRef,
    Purpose,
    ServingError,
    SwitchState,
)
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.rollout_store import Move, NewMove, RolloutStore
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.targets import (
    LINE,
    NOT_RUNNING,
    STARTING,
    VERSION,
    Resolved,
    Targets,
)

log = logging.getLogger(__name__)

MAX_REASON = 500
MAX_STEPS = 10
_SWITCHING = (SwitchState.WAITING, SwitchState.STARTING, SwitchState.CHECKING)


#: A version in another state cannot become a canary, see the registry.
_MOVABLE = (
    VersionStatus.CANDIDATE,
    VersionStatus.SHADOW,
    VersionStatus.CANARY,
    VersionStatus.LIVE,
)
MAX_VERSIONS = 50


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelChoice:
    target_id: str
    name: str
    problem: str | None
    """Why this model cannot get the task. None: it can."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskChoice:
    """What a person can choose for a new move of one task."""

    task: str
    is_moving: bool
    now: tuple[ModelChoice, ...]
    """The models that get it now, the most usual one first."""
    models: tuple[ModelChoice, ...]


class Rollouts:
    def __init__(
        self,
        parts: Parts,
        store: RolloutStore,
        targets: Targets,
        routing: Routing,
        *,
        changed: Callable[[], None],
        in_flight: Callable[[str], int | None],
    ) -> None:
        """``changed`` tells the gateway. ``in_flight`` counts the open requests of a model,
        and gives None when nobody knows it."""
        self._parts = parts
        self._store = store
        self._targets = targets
        self._routing = routing
        self._changed = changed
        self._in_flight = in_flight
        # A person and the app itself never change a move at the same time.
        self._lock = threading.RLock()

    # What a person does

    def choices(self) -> list[TaskChoice]:
        moving = {move.task for move in self._store.active()}
        snapshot = self._routing.without_moves()
        targets = snapshot.book.targets
        found = []
        for task in self._routing.policies.active().intact().tasks:
            now = self._routing.models_of_task(task.name, snapshot)
            names = [*(row.id for row in self._targets.rows()), *self._versions(task.line_id)]
            models = (self._choice(name, task.name) for name in names)
            found.append(
                TaskChoice(
                    task=task.name,
                    is_moving=task.name in moving,
                    now=tuple(
                        ModelChoice(target_id=t, name=targets[t].name, problem=None) for t in now
                    ),
                    models=tuple(m for m in models if [m.target_id] != now),
                )
            )
        return found

    def _versions(self, line_id: str | None) -> list[str]:
        if line_id is None:
            return []
        try:
            page = self._parts.registry.list_versions(
                line_id, statuses=_MOVABLE, limit=MAX_VERSIONS
            )
        except RegistryError as error:
            log.warning("The versions of a model line are not known: %s", error.detail)
            return []
        return [f"{VERSION}{version.id}" for version in page.items]

    def _choice(self, model: str, task: str) -> ModelChoice:
        target, problem = self._targets.resolve(model).target, None
        try:
            self._allowed(model, task)
        except TargetNotAllowedError as error:
            problem = error.detail
        return ModelChoice(target_id=target.id, name=target.name, problem=problem)

    def start(
        self,
        task: str,
        to_target_id: str,
        *,
        reason: str,
        steps: Sequence[RolloutStep],
        from_target_id: str | None = None,
    ) -> Move:
        reason, plan = _checked_reason(reason), _checked_steps(steps)
        with self._lock:
            if any(move.task == task for move in self._store.active()):
                raise RolloutConflictError(f"The task “{task}” already moves in steps.")
            if task not in {t.name for t in self._routing.policies.active().intact().tasks}:
                raise RolloutConflictError(
                    f"The active policy has no task “{task}”.",
                    next_step="Choose a task of the policy, or add this one to the policy first.",
                )
            to_model = self._model_of(to_target_id)
            new = self._allowed(to_model, task)
            from_model, old = self._old_model(task, new, from_target_id)
            has_server = self._targets.endpoint_of(to_target_id) is not None
            refusal = self._start_model(to_model, new.target.refusal)
            if refusal is not None and refusal.code != STARTING:
                raise TargetNotAllowedError(
                    f"“{new.target.name}” cannot answer now. {refusal.reason}",
                    next_step="Look at this model on the serving screen, then try again.",
                )
            try:
                self._mark_as_canary(to_target_id, plan[0].percent, reason)
            except TargetNotAllowedError:
                if not has_server and (server := self._targets.endpoint_of(to_target_id)):
                    self._parts.serving.stop(server.id)
                raise
            move = self._store.add(
                NewMove(
                    task=task,
                    from_model=from_model,
                    from_target_id=old.target.id,
                    from_name=old.target.name,
                    to_model=to_model,
                    to_target_id=to_target_id,
                    to_name=new.target.name,
                    plan=plan,
                    reason=reason,
                    is_ready=refusal is None,
                    stops_model=to_model.startswith(VERSION) and not has_server,
                ),
                reason if refusal is None else _starts(new.target.name),
            )
            self._changed()
            return self._finish(move) if move.is_last_step and refusal is None else move

    def next_step(
        self, rollout_id: str, *, reason: str | None = None, percent: int | None = None
    ) -> Move:
        reason = _checked_reason(reason) if reason is not None else None
        with self._lock:
            move = self._active(rollout_id)
            if move.is_last_step:
                if reason is None:
                    raise RolloutConflictError(
                        "This is the last step already.",
                        next_step="Give a reason to end the move now.",
                    )
                return self._finish(self._store.go_on(rollout_id, reason), at_once=True)
            position = move.now.position + 1
            if percent is not None:
                later = [i for i, s in enumerate(move.plan) if s.percent == percent]
                if not later or later[0] < position:
                    raise RolloutConflictError(
                        f"{percent}% is not a later step of this plan.",
                        next_step="Choose one of the later steps.",
                    )
                position = later[0]
            if move.ready_at is None:
                raise RolloutConflictError(
                    f"“{move.to_name}” is still starting, so this step has not begun.",
                    next_step="Wait until the model is ready.",
                )
            if reason is None and (refusal := self.why_not_yet(move, jumps=percent is not None)):
                raise refusal
            percent = move.plan[position].percent
            reason = reason or f"The step at {move.percent}% had its minimum time and requests."
            self._mark_as_canary(move.to_target_id, percent, reason)
            move = self._store.go_to(rollout_id, position, reason)
            self._changed()
            return self._finish(move) if move.is_last_step else move

    def why_not_yet(self, move: Move, *, jumps: bool = False) -> RolloutConflictError | None:
        """Why the next step needs a reason. None: it needs only the person's action."""
        if move.state is RolloutState.HELD:
            return RolloutConflictError(
                f"This step is on hold. {move.state_reason}",
                next_step="Give a reason to go on, or take the move back.",
            )
        if jumps:
            return RolloutConflictError(
                "A jump over the plan needs a reason.", next_step="Write why it is safe now."
            )
        missing = []
        if move.missing_requests:
            missing.append(f"{move.missing_requests:,} more requests")
        earliest = move.earliest_next
        if earliest is not None and (rest := earliest - self._parts.clock()).total_seconds() > 0:
            missing.append(f"{int(rest.total_seconds() // 60) + 1:,} more minutes")
        if not missing:
            return None
        return RolloutConflictError(
            f"This step still needs {' and '.join(missing)}.",
            next_step="Wait, or give a reason to go on now.",
        )

    def hold(self, rollout_id: str, *, reason: str) -> Move:
        reason = _checked_reason(reason)
        with self._lock:
            self._active(rollout_id)
            return self._store.hold(rollout_id, reason, self._parts.security.identity.current())

    def take_back(self, rollout_id: str, *, reason: str) -> Move:
        """When this returns, the gateway sends no new request of this task to the new model.
        Answers that are under way there end there."""
        reason = _checked_reason(reason)
        with self._lock:
            move = self._active(rollout_id)
            if move.switch_id is not None and self._is_live(move):
                raise RolloutConflictError(
                    f"“{move.to_name}” is the live version of its model line already.",
                    next_step="Roll the model line back on the serving screen.",
                )
            move = self._store.end(
                rollout_id, RolloutState.TAKEN_BACK, reason, self._parts.security.identity.current()
            )
            self._changed()
            try:
                self._mark_as_canary(move.to_target_id, 0, reason)
            except RouterError as error:
                # The traffic is back, and that is what counts now.
                log.warning("The registry did not take the new state: %s", error.detail)
            return move

    # What the app does by itself

    def look_after(self) -> None:
        """Called every few seconds. It never takes a step."""
        with self._lock:
            moves = self._store.active()
            if moves and self._routing.policies.active().policy is None:
                return  # The gateway refuses everything until a person has chosen a policy.
            for move in moves:
                try:
                    self._look_at(move)
                except Exception:
                    log.exception("A move in steps could not be looked after")
            for move in self._store.with_model_to_stop():
                try:
                    self._stop_model(move)
                except Exception:
                    log.exception("The model server of a move could not be stopped")

    def _look_at(self, move: Move) -> None:
        if self._targets.resolve(move.from_model).target.id == move.to_target_id:
            # Somebody switched the model line on the serving screen.
            self._finish(move)
            return
        new = self._routing.may_get(move.to_model, move.task)
        refusal = self._start_model(move.to_model, new.target.refusal)
        if refusal is not None and refusal.code == STARTING:
            return
        if refusal is None and not new.target.proofs:
            refusal = _not_passed(new, move.task)
        if refusal is not None:
            if move.state is RolloutState.RUNNING:
                reason = f"“{move.to_name}” cannot answer, so this step is on hold."
                self._store.hold(move.id, f"{reason} {refusal.reason}", THE_APP)
            return
        if move.ready_at is None:
            move = self._store.note(move.id, move.now.reason, is_ready=True)
            self._changed()
        if move.is_last_step and move.state is RolloutState.RUNNING:
            self._finish(move)

    def _start_model(self, model: str, refusal: Refusal | None) -> Refusal | None:
        """Start the model server of a version that has none, for example after a restart of
        the app. Returns what still keeps the model from answering."""
        if refusal is None or refusal.code != NOT_RUNNING or not model.startswith(VERSION):
            return refusal
        version_id = model.removeprefix(VERSION)

        def begin() -> Refusal | None:
            try:
                self._parts.serving.start(ModelRef.version(version_id), Purpose.PRODUCTION)
            except ServingError as error:
                return Refusal(code=error.code, reason=error.detail)
            return None

        endpoint = self._targets.endpoint_of(version_id)
        if endpoint is None or endpoint.state is EndpointState.STOPPED:
            # At most once a minute, because loading a model is much work.
            problem: Refusal | None = self._targets.ask("start", version_id, begin)
            if problem is not None:
                return problem
        return self._targets.version(version_id).target.refusal

    def _stop_model(self, move: Move) -> None:
        """After a move was taken back, once its last answer is complete."""
        endpoint = self._targets.endpoint_of(move.to_target_id)
        used = any(m.to_target_id == move.to_target_id for m in self._store.active())
        if endpoint is not None and not used and not self._is_live(move):
            if self._in_flight(move.to_target_id) != 0:
                return
            self._parts.serving.stop(endpoint.id)
        self._store.model_stopped(move.id)

    # After the last step

    def _finish(self, move: Move, *, at_once: bool = False) -> Move:
        """Make the new model the usual one. A new version becomes the live one of its line.
        When that does not work, the move stays at 100%, so the traffic does not change."""
        new_model = move.to_model
        try:
            if move.to_model.startswith(VERSION):
                line_id = self._parts.registry.get(move.to_target_id).line_id
                new_model = f"{LINE}{line_id}"
                if not self._is_live(move):
                    waiting = None if at_once else self._waits_for(move, line_id)
                    waiting = waiting or self._switch(move, line_id)
                    if waiting is not None:
                        # Asked again every few seconds, so it writes only what is new.
                        same = move.state_reason == waiting
                        return move if same else self._store.note(move.id, waiting)
                self._mark_as_live(move, line_id)
            self._routing.finish_move(move, new_model)
        except (ServingError, RegistryError, RouterError) as error:
            log.warning("The last step of a move could not be completed: %s", error.detail)
            reason = f"The last step is not complete. {error.detail}"
            self._store.set_switch(move.id, None)
            return self._store.hold(move.id, reason, THE_APP)
        done = f"“{move.to_name}” is the usual model for “{move.task}” now."
        move = self._store.end(move.id, RolloutState.FINISHED, done, THE_APP)
        self._changed()
        return move

    def _waits_for(self, move: Move, line_id: str) -> str | None:
        """A switch of the line moves every task that uses it. Those that a person has not
        moved yet must stay, so the switch waits for them."""
        if move.switch_id is not None:
            return None
        ready = {m.task for m in self._store.active() if m.is_last_step and _same(m, move)}
        others = [t for t in self._routing.tasks_of_line(line_id) if t not in ready]
        if not others:
            return None
        names = " and ".join(f"“{name}”" for name in others)
        return (
            f"“{move.to_name}” gets all of this task. Its model line is also for {names}, so "
            "the line switches when that has moved too."
        )

    def _switch(self, move: Move, line_id: str) -> str | None:
        """Returns what it still waits for, or None when the line is switched."""
        serving = self._parts.serving
        if move.switch_id is None:
            reason = f"The move of “{move.task}” is complete."
            switch = serving.switch(line_id, move.to_target_id, reason=reason)
            self._store.set_switch(move.id, switch.id)
        else:
            switch = serving.get_switch(move.switch_id)
        if switch.state in _SWITCHING:
            return "All steps are done. The model line is switching to the new version."
        if switch.state is not SwitchState.DONE:
            raise ServingError(switch.reason or "The model line did not switch.")
        return None

    def _is_live(self, move: Move) -> bool:
        return any(r.version_id == move.to_target_id for r in self._parts.serving.routes())

    # The registry

    def _mark_as_live(self, move: Move, line_id: str) -> None:
        """`serving` may have done it with the switch."""
        registry = self._parts.registry
        if registry.get(move.to_target_id).status is VersionStatus.LIVE:
            return
        before = registry.live(line_id)
        registry.set_status(
            move.to_target_id,
            VersionStatus.LIVE,
            reason=f"The move of “{move.task}” is complete.",
            replaces=before.id if before is not None else None,
        )

    def _mark_as_canary(self, target_id: str, percent: int, reason: str) -> None:
        """Write the share of a new version into the registry. It has one share, so with
        several tasks the largest counts, and up to 99%, because only a live version can have
        more. Raises TargetNotAllowedError when the registry refuses."""
        registry = self._parts.registry
        try:
            version = registry.get(target_id)
        except VersionNotFoundError:
            return  # A model outside of the registry.
        shares = [m.percent for m in self._store.active() if m.to_target_id == target_id]
        share = min(max([percent, *shares]), 99)
        try:
            if share == 0:
                if version.status is VersionStatus.CANARY:
                    registry.set_status(target_id, VersionStatus.CANDIDATE, reason=reason)
            elif version.status is not VersionStatus.LIVE and version.traffic_percent != share:
                registry.set_status(
                    target_id, VersionStatus.CANARY, reason=reason, traffic_percent=share
                )
        except RegistryError as error:
            raise TargetNotAllowedError(error.detail, next_step=error.next_step) from None

    # Finding the models

    def _active(self, rollout_id: str) -> Move:
        move = self._store.get(rollout_id)
        if not move.is_active:
            raise RolloutConflictError(
                "This move has already ended.", next_step="Start a new one if you need it."
            )
        return move

    def _model_of(self, target_id: str) -> str:
        """How a move names a model: a version of its own, or a model outside of `serving`."""
        if self._targets.row(target_id) is not None:
            return target_id
        try:
            self._parts.registry.get(target_id)
        except VersionNotFoundError:
            raise RouterNotFoundError(f"There is no model with the ID {target_id}.") from None
        return f"{VERSION}{target_id}"

    def _allowed(self, model: str, task: str) -> Resolved:
        """Only a model that passed the tests of this task may get it. It need not run yet."""
        new = self._routing.may_get(model, task)
        refusal = new.target.refusal
        if model.startswith(VERSION):
            check = self._parts.registry.can_serve(model.removeprefix(VERSION))
            if not check.allowed:
                raise TargetNotAllowedError(
                    f"“{new.target.name}” is not released. {' '.join(check.reasons)}",
                    next_step=check.next_step,
                )
        elif refusal is not None:
            raise TargetNotAllowedError(
                f"“{new.target.name}” cannot answer now. {refusal.reason}",
                next_step="Look at this model on the models screen, then try again.",
            )
        if not new.target.proofs:
            raise TargetNotAllowedError(_not_passed(new, task).reason)
        return new

    def _old_model(self, task: str, new: Resolved, wanted: str | None) -> tuple[str, Resolved]:
        """The model that gives the task away: how the policy names it, and what it is now."""
        now = self._routing.models_of_task(task)
        others = [target_id for target_id in now if target_id != new.target.id]
        if not now:
            raise RolloutConflictError(
                f"No model gets the task “{task}” now, so there is nothing to move.",
                next_step="Name a model for this task in the policy, or give each agent a "
                "usual model.",
            )
        if not others:
            raise RolloutConflictError(
                f"“{new.target.name}” already gets the task “{task}”.",
                next_step="Choose another model.",
            )
        if wanted is None and new.target.version_id and new.target.line_id:
            # A new version usually follows the live one of its own line.
            live = self._targets.resolve(f"{LINE}{new.target.line_id}").target.id
            wanted = live if live in others else None
        if wanted is None:
            if len(others) > 1:
                raise RolloutConflictError(
                    f"Several models get the task “{task}” now.",
                    next_step="Choose which of them gives it away.",
                )
            wanted = others[0]
        if wanted not in others:
            raise RolloutConflictError(
                f"The model that should give “{task}” away does not get it now.",
                next_step="Choose a model that gets this task now.",
            )
        return self._routing.named(wanted)


def _same(one: Move, other: Move) -> bool:
    return one.to_target_id == other.to_target_id


def _starts(name: str) -> str:
    return f"“{name}” is starting. Its share begins as soon as it is ready."


def _not_passed(model: Resolved, task: str) -> Refusal:
    reason = f"“{model.target.name}” has not passed the tests for “{task}”."
    return Refusal(code="router.not_passed", reason=reason)


def _checked_reason(reason: str) -> str:
    reason = " ".join(reason.split())
    if not reason or len(reason) > MAX_REASON:
        raise RolloutConflictError(
            f"This needs a reason of 1 to {MAX_REASON} characters.",
            next_step="Write in one sentence why you do it.",
        )
    return reason


def _checked_steps(steps: Sequence[RolloutStep]) -> tuple[RolloutStep, ...]:
    percents = [step.percent for step in steps]
    if (
        not 1 <= len(percents) <= MAX_STEPS
        or percents != sorted(set(percents))
        or percents[0] < 1
        or percents[-1] != 100
        or any(step.min_minutes < 0 or step.min_requests < 0 for step in steps)
    ):
        raise RolloutConflictError(
            f"A plan has 1 to {MAX_STEPS} steps. Each one is larger than the one before, "
            "and the last one is 100%.",
            next_step="Correct the steps.",
        )
    return tuple(steps)

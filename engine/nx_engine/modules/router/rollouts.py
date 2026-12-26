"""Moving a task from one model to another in steps (RTR-6).

A step needs a person, unless that person has let the app take the next one (RTR-13). By
itself the app starts the model server of a new version, holds a step or takes it back when a
limit is passed, and after the last step it makes the new model the usual one. The gateway
splits the requests, see ``nx_gateway.decide``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from nx_gateway.decide import price_at
from nx_gateway.settings import Refusal

from nx_engine.contracts.cost import BudgetScope
from nx_engine.contracts.pricing import Money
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
    ServingError,
    SwitchState,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.router.approval import Approval
from nx_engine.modules.router.job_budgets import is_free, set_job_budget
from nx_engine.modules.router.model_servers import ModelServers
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policy_checks import STARTING
from nx_engine.modules.router.rollout_limits import (
    LimitAction,
    LimitKind,
    LimitState,
    RolloutLimit,
    checked,
)
from nx_engine.modules.router.rollout_store import ByTheApp, Move, NewMove, RolloutStore
from nx_engine.modules.router.rollout_watch import Breach, RolloutWatch, scoring_job
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.scoring import why_not_scored
from nx_engine.modules.router.targets import (
    LINE,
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
_ALERT = ByTheApp(details={})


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
        servers: ModelServers,
        watch: RolloutWatch,
        approval: Approval,
        *,
        changed: Callable[[], None],
        log_problem: Callable[[], str | None],
    ) -> None:
        """``changed`` tells the gateway. ``log_problem`` says why its log does not arrive."""
        self._parts = parts
        self._store = store
        self._targets = targets
        self._routing = routing
        self._changed = changed
        self._servers = servers
        self._watch = watch
        self.log_problem = log_problem
        self._approval = approval
        servers.used_by(lambda: {move.to_target_id for move in store.active()})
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
            self.allowed(model, task)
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
        limits: Sequence[RolloutLimit] = (),
        goes_on_alone: bool = False,
    ) -> Move:
        reason, plan, limits = checked_reason(reason), _checked_steps(steps), checked(limits)
        if goes_on_alone and not limits:
            raise RolloutConflictError(
                "The app takes no step by itself without a limit.",
                next_step="Set a limit, or take each step yourself.",
            )
        with self._lock:
            if any(move.task == task for move in self._store.active()):
                raise RolloutConflictError(f"The task “{task}” already moves in steps.")
            if task not in {t.name for t in self._routing.policies.active().intact().tasks}:
                raise RolloutConflictError(
                    f"The active policy has no task “{task}”.",
                    next_step="Choose a task of the policy, or add this one to the policy first.",
                )
            to_model = self.model_of(to_target_id)
            new = self.allowed(to_model, task)
            from_model, old = self._old_model(task, new, from_target_id)
            earlier = sum(move.task == task for move in self._store.every())
            self._approval.of_move(
                task, old.target, new.target, plan, earlier, by_itself=goes_on_alone
            )
            move_id = new_id()
            for limit in limits:
                self._prepare_limit(limit, move_id, task, new)
            has_server = self._targets.endpoint_of(to_target_id) is not None
            refusal = self._servers.start(to_model, new.target.refusal)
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
                    id=move_id,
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
                    limits=tuple(limits),
                    goes_on_alone=goes_on_alone,
                ),
                reason if refusal is None else _starts(new.target.name),
            )
            self._changed()
            return self._finish(move) if move.is_last_step and refusal is None else move

    def next_step(
        self, rollout_id: str, *, reason: str | None = None, percent: int | None = None
    ) -> Move:
        reason = checked_reason(reason) if reason is not None else None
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

    def _prepare_limit(self, limit: RolloutLimit, move_id: str, task: str, new: Resolved) -> None:
        """A limit that nobody could ever measure would only stop the move later."""
        if limit.kind is LimitKind.QUALITY:
            if (problem := why_not_scored(self._parts, self._line_of_task(task))) is not None:
                raise RolloutConflictError(
                    f"The quality cannot be measured. {problem.detail}",
                    next_step=problem.next_step or "Leave out the limit for the quality.",
                )
            if limit.budget is None or limit.budget.total_picos <= 0:
                raise RolloutConflictError(
                    "The scores cost money, so they need a limit above zero.",
                    next_step="Enter what they may cost at most.",
                )
            name = f"Scores for the move of “{task}”"
            why = "Set together with the move."
            set_job_budget(self._parts, name, scoring_job(move_id), limit.budget, reason=why)
        if limit.kind is LimitKind.COST and not is_free(new.target):
            price = price_at(new.target, self._parts.clock())
            if price is None:
                raise RolloutConflictError(
                    f"Nobody knows what “{new.target.name}” costs, so this limit cannot be kept.",
                    next_step="Enter its price on the prices screen first.",
                )
            if price.currency != limit.currency:
                raise RolloutConflictError(
                    f"“{new.target.name}” costs {price.currency}, so the limit must be in it, too.",
                    next_step=f"Enter the limit in {price.currency}.",
                )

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
        for one in move.limits:
            if one.state in (LimitState.OVER, LimitState.NOT_MEASURED):
                what = "over its limit" if one.state is LimitState.OVER else "not known"
                return RolloutConflictError(
                    f"{_NAMES[one.limit.kind]} {what} now.",
                    next_step="Wait, or give a reason to go on now.",
                )
        missing = []
        few = [w for w in move.limits if w.state is LimitState.TOO_FEW]
        requests = [
            w.limit.min_requests - w.measured for w in few if w.limit.kind is not LimitKind.QUALITY
        ]
        if (count := max([move.missing_requests, *requests])) > 0:
            missing.append(f"{count:,} more requests")
        missing += [
            f"{w.limit.min_requests - w.measured:,} more scored answers"
            for w in few
            if w.limit.kind is LimitKind.QUALITY
        ]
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
        reason = checked_reason(reason)
        with self._lock:
            self._active(rollout_id)
            return self._store.hold(rollout_id, reason, self._parts.security.identity.current())

    def take_back(self, rollout_id: str, *, reason: str) -> Move:
        """When this returns, the gateway sends no new request of this task to the new model.
        Answers that are under way there end there."""
        reason = checked_reason(reason)
        with self._lock:
            move = self._active(rollout_id)
            if move.switch_id is not None and self._is_live(move):
                raise RolloutConflictError(
                    f"“{move.to_name}” is the live version of its model line already.",
                    next_step="Roll the model line back on the serving screen.",
                )
            return self._give_back(move, reason)

    def _give_back(self, move: Move, reason: str, act: ByTheApp | None = None) -> Move:
        actor = THE_APP if act is not None else self._parts.security.identity.current()
        move = self._store.end(move.id, RolloutState.TAKEN_BACK, reason, actor, act=act)
        self._changed()
        self._mark_smaller_share(move, 0, reason)
        return move

    def _mark_smaller_share(self, move: Move, percent: int, reason: str) -> None:
        try:
            self._mark_as_canary(move.to_target_id, percent, reason)
        except RouterError as error:
            # The traffic is back, and that is what counts now.
            log.warning("The registry did not take the new state: %s", error.detail)

    def _line_of_task(self, task: str) -> str | None:
        tasks = self._routing.policies.active().intact().tasks
        return next((t.line_id for t in tasks if t.name == task), None)

    def line_of(self, rollout_id: str) -> str | None:
        """The model line whose judge scores the answers of this move."""
        try:
            return self._line_of_task(self._store.get(rollout_id).task)
        except RouterNotFoundError:
            return None

    def spent_on_scores(self, move: Move) -> Money | None:
        budgets = self._parts.cost.budgets(BudgetScope.JOB, scoring_job(move.id))
        return budgets[0][1].spent if budgets else None

    def alert_seen(self, rollout_id: str) -> Move:
        with self._lock:
            return self._store.alert_seen(rollout_id)

    # What the app does by itself

    def look_after(self) -> None:
        """Called every few seconds."""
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
                    if self._servers.stop_unless_needed(move.to_target_id):
                        self._store.model_stopped(move.id)
                except Exception:
                    log.exception("The model server of a move could not be stopped")

    def _look_at(self, move: Move) -> None:
        if self._targets.resolve(move.from_model).target.id == move.to_target_id:
            # Somebody switched the model line on the serving screen.
            self._finish(move)
            return
        if move.limits and move.ready_at is not None and move.switch_id is None:
            breaches = self._watch.look(move.id, move.now.number, move.to_name)
            if breaches and self._act(move, breaches):
                return
            move = self._store.get(move.id)
        new = self._routing.may_get(move.to_model, move.task)
        refusal = self._servers.start(move.to_model, new.target.refusal)
        if refusal is not None and refusal.code == STARTING:
            return
        if refusal is None and not new.target.proofs:
            refusal = _not_passed(new, move.task)
        if refusal is not None:
            if move.state is RolloutState.RUNNING:
                reason = f"“{move.to_name}” cannot answer, so this step is on hold."
                self._store.hold(move.id, f"{reason} {refusal.reason}", THE_APP, act=_ALERT)
            return
        if move.ready_at is None:
            move = self._store.note(move.id, move.now.reason, is_ready=True)
            self._changed()
        if move.state is not RolloutState.RUNNING:
            return
        if move.is_last_step:
            self._finish(move)
        elif move.goes_on_alone and self.log_problem() is None and self.why_not_yet(move) is None:
            # Nothing is missing, so every limit was measured, and is kept.
            self._step_alone(move)

    def _step_alone(self, move: Move) -> None:
        position = move.now.position + 1
        percent = move.plan[position].percent
        kept = _all_of([_NAMES_IN_TEXT[one.limit.kind] for one in move.limits])
        reason = (
            f"The step at {move.percent}% had its minimum time and requests, and it kept the "
            f"{'limits' if len(move.limits) > 1 else 'limit'} for {kept}. The app took the next "
            "step by itself, as chosen at the start."
        )
        self._mark_as_canary(move.to_target_id, percent, reason)
        act = ByTheApp(details={"measured": _measured(move)}, is_alert=False)
        move = self._store.go_to(move.id, position, reason, act=act)
        self._changed()
        if move.is_last_step:
            self._finish(move)

    # When a limit is passed

    def _act(self, move: Move, breaches: Sequence[Breach]) -> bool:
        """The stronger action counts. False: the step is on hold already, and that is all that
        is to do."""
        first, now = breaches[0], self._parts.clock()
        action, back_to = first.action, move.step_before
        if action is LimitAction.STEP_BACK and back_to is None:
            action = LimitAction.TO_START
        old = None if action is LimitAction.HOLD else self._why_not_back(move)
        if old is not None and old.nobody_else:
            action = LimitAction.HOLD
        if action is LimitAction.HOLD and move.state is RolloutState.HELD:
            return False
        percent = 0 if back_to is None else move.plan[back_to].percent
        done = {
            LimitAction.HOLD: "put this step on hold",
            LimitAction.STEP_BACK: f"went back to {percent}%",
            LimitAction.TO_START: f"gave the whole task back to “{move.from_name}”",
        }[action]
        parts = [first.words, _lasted(first, now)]
        if others := [_NAMES_IN_TEXT[b.kind] for b in breaches[1:]]:
            parts.append(f"The app also looked at the limit for {_all_of(others)}.")
        parts.append(f"At {_clock(now)} the app {done}.")
        if old is not None:
            parts.append(old.words)
        reason = " ".join(part for part in parts if part)
        act = ByTheApp(
            details={
                "limit": first.kind,
                "limit_value": f"{first.threshold:g}",
                "measured_value": f"{first.value:g}" if first.value is not None else None,
                "over_since": first.since.isoformat() if first.since is not None else None,
                "action": action,
            }
        )
        if action is LimitAction.HOLD:
            self._store.hold(move.id, reason, THE_APP, act=act)
        elif action is LimitAction.TO_START or back_to is None:
            self._give_back(move, reason, act)
        else:
            self._store.go_to(move.id, back_to, reason, act=act)
            self._changed()
            self._mark_smaller_share(move, percent, reason)
        return True

    def _why_not_back(self, move: Move) -> _OldIsGone | None:
        """None: the old model takes the requests again. Else the gateway asks the others."""
        old = self._routing.may_get(move.from_model, move.task).target
        refusal = self._servers.start(move.from_model, old.refusal)
        if refusal is None or refusal.code == STARTING:
            return None
        snapshot = self._routing.without_moves()
        others = [
            snapshot.book.targets[target_id].name
            for target_id in self._routing.models_of_task(move.task, snapshot)
            if target_id not in (move.from_target_id, old.id, move.to_target_id)
        ]
        gone = f"“{move.from_name}” cannot answer any more. {refusal.reason}"
        if not others:
            return _OldIsGone(
                f"It could not go back: {gone} No other model may get this task.", nobody_else=True
            )
        return _OldIsGone(f"{gone} The gateway asks “{others[0]}” instead.", nobody_else=False)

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
            return self._store.hold(move.id, reason, THE_APP, act=_ALERT)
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
        names = _all_of([f"“{name}”" for name in others])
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
        return self._servers.is_live(move.to_target_id)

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

    def model_of(self, target_id: str) -> str:
        """How a move or a shadow names a model: a version, or a model outside of `serving`."""
        if self._targets.row(target_id) is not None:
            return target_id
        try:
            self._parts.registry.get(target_id)
        except VersionNotFoundError:
            raise RouterNotFoundError(f"There is no model with the ID {target_id}.") from None
        return f"{VERSION}{target_id}"

    def allowed(self, model: str, task: str) -> Resolved:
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


@dataclass(frozen=True, slots=True)
class _OldIsGone:
    words: str
    nobody_else: bool
    """Without the new model, nobody would answer this task."""


_NAMES = {
    LimitKind.QUALITY: "The quality of the answers is",
    LimitKind.ERRORS: "The share of errors is",
    LimitKind.TIME: "The time for an answer is",
    LimitKind.COST: "The cost of a request is",
}
_NAMES_IN_TEXT = {
    LimitKind.QUALITY: "the quality",
    LimitKind.ERRORS: "the errors",
    LimitKind.TIME: "the time",
    LimitKind.COST: "the cost",
}


def _measured(move: Move) -> str:
    """For the activity log: each value with its limit."""
    values = (f"{w.limit.kind}={w.value:g} limit={w.limit.threshold:g}" for w in move.limits)
    return ", ".join(values)


def _clock(moment: datetime) -> str:
    """The app does not know the time zone of the reader here, so it names the one it means."""
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _lasted(breach: Breach, now: datetime) -> str:
    if breach.since is None or breach.since >= now:
        return ""
    minutes = int((now - breach.since).total_seconds() // 60)
    lasted = {0: "less than a minute", 1: "1 minute"}.get(minutes, f"{minutes:,} minutes")
    return f"It has been like this since {_clock(breach.since)} ({lasted})."


def _all_of(names: Sequence[str]) -> str:
    """For example "the errors, the time and the cost"."""
    return " and ".join(part for part in (", ".join(names[:-1]), names[-1]) if part)


def _same(one: Move, other: Move) -> bool:
    return one.to_target_id == other.to_target_id


def _starts(name: str) -> str:
    return f"“{name}” is starting. Its share begins as soon as it is ready."


def _not_passed(model: Resolved, task: str) -> Refusal:
    reason = f"“{model.target.name}” has not passed the tests for “{task}”."
    return Refusal(code="router.not_passed", reason=reason)


def checked_reason(reason: str) -> str:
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

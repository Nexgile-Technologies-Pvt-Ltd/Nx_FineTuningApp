"""Puts the policy, the agents, the models and their proofs together.

The gateway gets the active policy this way, and the screens the same for a draft. So the
test field and the comparison use the very decision that a real request gets.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from nx_gateway import decide as rules
from nx_gateway import settings as gateway
from nx_gateway.settings import Key, Listen, Refusal

from nx_engine.contracts.projects import ProjectsError
from nx_engine.contracts.router import (
    Decision,
    DecisionFilter,
    RouteRequest,
    RouterError,
    RouterNotFoundError,
)
from nx_engine.modules.router import log_queries
from nx_engine.modules.router.agents import Agents
from nx_engine.modules.router.budgets import GatewayBudgets
from nx_engine.modules.router.copies import capture_of
from nx_engine.modules.router.decision_log import as_candidate
from nx_engine.modules.router.elsewhere import COPY
from nx_engine.modules.router.learned_store import LearnedStore
from nx_engine.modules.router.models import AgentRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policies import (
    Policies,
    PolicyDraft,
    PolicyNotAllowedError,
    PolicyVersion,
)
from nx_engine.modules.router.policy import (
    RoutingPolicy,
    RoutingTask,
    for_gateway,
    with_task_moved,
)
from nx_engine.modules.router.policy_checks import (
    STARTING,
    Facts,
    FindingLevel,
    PolicyFinding,
    problems,
    warnings,
)
from nx_engine.modules.router.policy_words import (
    Names,
    PolicyChange,
    PolicyWords,
    TrafficMove,
    changes,
    first_models,
    moves,
    words_of,
)
from nx_engine.modules.router.proofs import Proofs
from nx_engine.modules.router.rollout_store import Move, RolloutStore
from nx_engine.modules.router.shadow_store import Shadow, ShadowStore
from nx_engine.modules.router.share_alerts import expected_passages
from nx_engine.modules.router.snapshot import Snapshot, put_together
from nx_engine.modules.router.targets import LINE, NOT_RUNNING, Resolved, Targets

DAMAGED = Refusal(
    code="router.policy_damaged",
    reason="The routing policy was changed outside of the app, so nobody knows its hard limits.",
)


class TaskNotForKeyError(RouterError):
    code = "router.task_not_allowed"
    status = 403
    next_step = "Use a key that is for this task, or leave the task out."


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyComparison:
    changes: tuple[PolicyChange, ...]
    """What is written differently."""
    moves: tuple[TrafficMove, ...]
    """Which requests would go to another model, by the tests and prices of today."""


@dataclass(frozen=True, slots=True, kw_only=True)
class DraftReview:
    revision: int
    findings: tuple[PolicyFinding, ...]
    against_active: PolicyComparison
    active_changed: PolicyComparison | None
    """What another person or window changed since the draft was begun. None: nothing."""
    can_activate: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class TriedHardCase:
    """What a sign of a hard case would do with this request."""

    rule_name: str
    target_id: str
    target_name: str
    may_answer: bool
    reason: str
    """Why the stronger model may, or may not, answer this request."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TriedRequest:
    """What the test field shows."""

    decision: Decision
    rule_names: tuple[str, ...]
    """All rules that fit. The first one decided."""
    limit_names: tuple[str, ...]
    """The hard limits that counted."""
    unknown_task: bool
    hard_case: TriedHardCase | None
    """None when no rule for hard cases fits, or when its model answers anyway."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskTraffic:
    """How many requests the policy could not give a task."""

    requests: int
    unknown_task: int
    """The agent named a task that the policy does not know."""
    no_task: int
    """The agent named none, and no sign recognised one."""


def _counts_now(old: Resolved, new: Resolved) -> bool:
    """While the new model is not running, the old one gets everything, and no request counts
    as a mistake of the new one."""
    return _may_run(new) and old.target.id != new.target.id


def _may_run(model: Resolved) -> bool:
    """False while its model server is away or loads."""
    refusal = model.target.refusal
    return refusal is None or refusal.code not in (NOT_RUNNING, STARTING)


class Routing:
    def __init__(
        self,
        parts: Parts,
        agents: Agents,
        targets: Targets,
        rollouts: RolloutStore,
        shadows: ShadowStore,
        budgets: GatewayBudgets,
        learned: LearnedStore,
    ) -> None:
        self._parts = parts
        self._agents = agents
        self._targets = targets
        self._rollouts = rollouts
        self._shadows = shadows
        self._budgets = budgets
        self._learned = learned
        self._proofs = Proofs(parts, targets)
        self.policies = Policies(parts)

    # For the gateway

    def snapshot(self, listen: Listen) -> Snapshot:
        """When the active policy was changed outside of the app, nobody knows its hard limits
        any more. Then every request is refused, with that reason."""
        version = self.policies.active()
        if version.policy is not None:
            return self._snapshot(
                version.policy,
                version,
                listen,
                moving=self._rollouts.active(),
                shadows=self._shadows.active(),
                with_budgets=True,
                with_router_models=True,
            )
        return self._snapshot(RoutingPolicy(), version, listen, refusal=DAMAGED, with_budgets=True)

    def _snapshot(
        self,
        policy: RoutingPolicy,
        version: PolicyVersion | None,
        listen: Listen | None = None,
        *,
        refusal: Refusal | None = None,
        moving: Sequence[Move] = (),
        shadows: Sequence[Shadow] = (),
        with_budgets: bool = False,
        with_router_models: bool = False,
    ) -> Snapshot:
        """Without budgets and router models, it shows what the policy itself says."""
        agents = self._agents.rows()
        named = {row.model for row in agents if row.model is not None} | policy.model_names()
        named |= {model for move in moving for model in (move.from_model, move.to_model)}
        named |= {shadow.model for shadow in shadows}
        models = {name: self._resolve(name, policy.tasks) for name in sorted(named)}
        if refusal is not None:
            models = {
                name: replace(found, target=found.target.model_copy(update={"refusal": refusal}))
                for name, found in models.items()
            }
        budgets: gateway.Budgets | None = gateway.Budgets()
        if with_budgets:
            lines = [m.target.line_id for m in models.values()]
            budgets = self._budgets.read(
                agents=[row.id for row in agents],
                projects=[row.project_id for row in agents],
                lines=[line for line in lines if line is not None],
                shadows=[shadow.id for shadow in shadows if shadow.limit is not None],
            )
        with self._parts.read_session() as session:
            passages = expected_passages(session)
        snapshot = put_together(
            budgets=budgets,
            expected_passages=passages,
            capture=capture_of(self._parts.traces),
            listen=listen or Listen(),
            agents=agents,
            keys=self._agents.key_rows(),
            models=models,
            policy=for_gateway(
                policy,
                version.id if version else "",
                version.number if version else 0,
                {name: model.target.id for name, model in models.items()},
            ),
            fallback=policy.fallback,
            moves=[
                gateway.Move(
                    id=move.id,
                    step=move.now.number,
                    task=move.task,
                    from_target_id=models[move.from_model].target.id,
                    to_target_id=models[move.to_model].target.id,
                    percent=move.percent,
                    sample_percent=move.sample_percent,
                )
                for move in moving
                if _counts_now(models[move.from_model], models[move.to_model])
            ],
            shadows=[
                gateway.Shadow(
                    id=shadow.id,
                    task=shadow.task,
                    target_id=models[shadow.model].target.id,
                    percent=shadow.percent,
                    keeps_texts=shadow.is_scored,
                )
                for shadow in shadows
                if _may_run(models[shadow.model])
            ],
        )
        if with_router_models:
            settings = self.with_router_models(snapshot.book).settings
            return Snapshot(snapshot.bundle.model_copy(update={"settings": settings}))
        return snapshot

    def _resolve(self, name: str, tasks: Sequence[RoutingTask]) -> Resolved:
        found = self._targets.resolve(name)
        proofs = self._proofs.of(found.target, tasks)
        return replace(found, target=found.target.model_copy(update={"proofs": proofs}))

    def asks_for_profiles(self) -> bool:
        """The draft counts, too, so that the profiles are there when it becomes active."""
        draft = self.policies.draft()
        policies = (self.policies.active().policy, draft.policy if draft is not None else None)
        return any(h.unfamiliar for p in policies if p is not None for h in p.hard_cases)

    # Moving a task in steps

    def may_get(self, model: str, task: str) -> Resolved:
        """The model with its proof for this task, if it has one."""
        policy = self.policies.active().intact()
        return self._resolve(model, [t for t in policy.tasks if t.name == task])

    def without_moves(self) -> Snapshot:
        version = self.policies.active()
        return self._snapshot(version.intact(), version)

    def book_of(self, policy: RoutingPolicy) -> rules.Book:
        """The settings with this policy, without moves in steps and without budgets."""
        return self._snapshot(policy, None).book

    def with_router_models(self, book: rules.Book) -> rules.Book:
        """The same settings with the router models that are on, where they beat these rules."""
        learned = self._learned.for_gateway(book)
        return rules.Book(book.settings.model_copy(update={"learned": learned}))

    def models_of_task(self, task: str, snapshot: Snapshot | None = None) -> list[str]:
        """The IDs of the models that get this task by the policy alone, the most usual one
        first. ``snapshot`` saves the time to put it together again."""
        book = (snapshot or self.without_moves()).book
        return first_models(book, task, self._parts.clock())

    def tasks_of_line(self, line_id: str) -> list[str]:
        """The tasks that the live version of this model line may get, if it runs."""
        policy, line = self.policies.active().intact(), f"{LINE}{line_id}"
        usual = any(row.model == line for row in self._agents.rows())
        return [
            task.name
            for task in policy.tasks
            if task.line_id == line_id
            and (usual or any(line in r.models and r.is_for(task.name) for r in policy.rules))
        ]

    def named(self, target_id: str) -> tuple[str, Resolved]:
        """How the policy or an agent names this model now. A model line goes first, because
        that name stays right after a switch."""
        named = {row.model for row in self._agents.rows() if row.model is not None}
        named |= self.policies.active().intact().model_names()
        for name in sorted(named, key=lambda name: (not name.startswith(LINE), name)):
            found = self._targets.resolve(name)
            if found.target.id == target_id:
                return name, found
        raise RouterNotFoundError(f"Nothing names a model with the ID {target_id}.")

    def named_now(self, target_id: str) -> Resolved | None:
        """The model with this ID, when the policy or an agent names it now."""
        try:
            return self.named(target_id)[1]
        except RouterNotFoundError:
            return None

    def finish_move(self, move: Move, new_model: str) -> PolicyVersion | None:
        """The new model keeps the task for good. None when the active policy already says
        so, as it does for a new version of the same model line."""
        old = self._targets.resolve(move.from_model).target.id
        new = self._targets.resolve(new_model).target.id
        if old == new or old not in self.models_of_task(move.task):
            return None
        before, names = self.policies.active(), (move.task, move.from_model, new_model)
        policy = with_task_moved(before.intact(), *names, agents=())
        if old in self.models_of_task(move.task, self._snapshot(policy, None)):
            agents = [row.id for row in self._agents.rows() if row.model == move.from_model]
            policy = with_task_moved(before.intact(), *names, agents=agents)
        reason = f"The task “{move.task}” has moved from “{move.from_name}” to “{move.to_name}”."
        return self.policies.replace_active(before, policy, reason=reason)

    # Changing the policy

    def review(self) -> DraftReview | None:
        """The check of the draft, and what it changes. None without a draft."""
        draft = self.policies.draft()
        if draft is None:
            return None
        active = self.policies.active()
        findings = self.check(draft.policy)
        return DraftReview(
            revision=draft.revision,
            findings=tuple(findings),
            can_activate=draft.based_on == active.id
            and not any(finding.level is FindingLevel.PROBLEM for finding in findings),
            against_active=self.compare(active.policy or RoutingPolicy(), draft.policy),
            active_changed=None
            if draft.based_on == active.id
            else self.compare(
                self.policies.get(draft.based_on).policy or RoutingPolicy(),
                active.policy or RoutingPolicy(),
            ),
        )

    def check(self, policy: RoutingPolicy) -> list[PolicyFinding]:
        facts = self._facts(policy)
        found = problems(policy, facts)
        there = policy.model_names() - facts.removed_models
        models = {name: self._resolve(name, policy.tasks).target for name in sorted(there)}
        return found + warnings(policy, facts, models)

    def _facts(self, policy: RoutingPolicy) -> Facts:
        everybody = self._agents.with_archived()
        agents = policy.agent_ids()
        lines = {task.line_id for task in policy.tasks if task.line_id is not None}
        return Facts(
            removed_models=frozenset(m for m in policy.model_names() if not self._is_there(m)),
            missing_agents=frozenset(agents - everybody.keys()),
            archived_agents=frozenset(
                a for a in agents & everybody.keys() if everybody[a].archived_at is not None
            ),
            missing_lines=frozenset(line for line in lines if not self._has_line(line)),
            names=self._names(everybody),
        )

    def _is_there(self, model: str) -> bool:
        if model.startswith(LINE):
            return self._has_line(model.removeprefix(LINE))
        if model.startswith(COPY):
            return self._targets.has_copy(model)
        return self._targets.row(model) is not None

    def _has_line(self, line_id: str) -> bool:
        try:
            self._parts.projects.get_line(line_id)
        except ProjectsError:
            return False
        return True

    def compare(self, before: RoutingPolicy, after: RoutingPolicy) -> PolicyComparison:
        names = self._names(self._agents.with_archived())
        return PolicyComparison(
            changes=tuple(changes(before, after, names)),
            moves=tuple(
                moves(
                    self._snapshot(before, None).book,
                    self._snapshot(after, None).book,
                    names,
                    self._parts.clock(),
                )
            ),
        )

    def words(self, policy: RoutingPolicy) -> PolicyWords:
        return words_of(policy, self._names(self._agents.with_archived()))

    def _names(self, everybody: Mapping[str, AgentRow]) -> Names:
        return Names(
            model=self._targets.display_name,
            agent=lambda agent_id: everybody[agent_id].name if agent_id in everybody else agent_id,
            line=self._targets.line_name,
        )

    def check_draft(self, revision: int) -> None:
        """Another draft than this one is refused when it should become active."""
        draft = self.policies.draft()
        if draft is not None and draft.revision == revision:
            self._require_no_problem(draft)

    def activate_draft(self, *, revision: int, reason: str) -> PolicyVersion:
        self.check_draft(revision)
        return self.policies.activate_draft(revision=revision, reason=reason)

    def _require_no_problem(self, draft: PolicyDraft) -> None:
        found = problems(draft.policy, self._facts(draft.policy))
        if found:
            more = f" There are {len(found) - 1} more problems." if len(found) > 1 else ""
            raise PolicyNotAllowedError(found[0].text + more)

    def return_to(self, version_id: str, *, reason: str = "") -> PolicyVersion:
        """With one click, so a reason is welcome but not needed."""
        version = self.policies.get(version_id)
        if (problem := self.problem_of(version)) is not None:
            usable = self.usable_before(version)
            raise PolicyNotAllowedError(
                f"Version {version.number} cannot become active again. {problem}",
                next_step=f"Return to version {usable.number}, the last one before it that "
                "still works."
                if usable is not None
                else "No version before it works either. Change the active policy instead.",
            )
        reason = reason if reason.strip() else f"Return to version {version.number}."
        return self.policies.return_to(version_id, reason=reason)

    def problem_of(self, version: PolicyVersion) -> str | None:
        """Why an old version cannot become active again."""
        if version.policy is None:
            return "It was changed outside of the app."
        found = problems(version.policy, self._facts(version.policy))
        return found[0].text if found else None

    def usable_before(self, version: PolicyVersion) -> PolicyVersion | None:
        """The newest version before this one that can become active."""
        return next(
            (
                earlier
                for earlier in self.policies.versions()
                if earlier.number < version.number and self.problem_of(earlier) is None
            ),
            None,
        )

    # The test field

    def try_out(
        self,
        request: RouteRequest,
        *,
        policy: RoutingPolicy | None = None,
        has_tools: bool = False,
        key_id: str | None = None,
    ) -> TriedRequest:
        """What would happen to this request with the active policy, or with another one."""
        self._agents.get(request.agent_id)
        active, moving = self.policies.active(), self._rollouts.active()
        if policy is None:
            snapshot = self._snapshot(active.intact(), active, moving=moving, with_budgets=True)
        else:
            snapshot = self._snapshot(policy, None, moving=moving, with_budgets=True)
        book = snapshot.book
        try:
            decision = rules.decide(
                book,
                rules.Request(
                    agent_id=request.agent_id,
                    at=self._parts.clock(),
                    conversation=request.conversation_id,
                    named_task=request.task,
                    data_class=request.data_class,
                    region=request.region,
                    user_group=request.user_group,
                    has_tools=has_tools,
                    input_tokens=request.input_tokens,
                    max_output_tokens=request.max_output_tokens,
                ),
                _key(snapshot, key_id, request.agent_id),
            )
        except rules.TaskNotAllowedError:
            raise TaskNotForKeyError(
                f"This key is not for the task “{request.task}”."
                if request.task
                else "This key is only for some tasks, and the request names none."
            ) from None
        used = book.settings.policy
        assert used is not None
        candidates = decision.as_dict(book)["candidates"]
        return TriedRequest(
            decision=Decision(
                policy_version_id=decision.policy_version_id or "",
                policy_number=decision.policy_number or 0,
                agent_id=request.agent_id,
                task=decision.task,
                rule_ids=decision.rule_ids,
                candidates=tuple(
                    as_candidate(c, decision.task, c["cost_picos"]) for c in candidates
                ),
                reason=decision.reason,
                target_id=decision.plan[0] if decision.plan else None,
            ),
            rule_names=tuple(r.name for r in used.rules if r.id in decision.rule_ids),
            limit_names=tuple(
                limit.name for limit in used.limits if limit.id in decision.limit_ids
            ),
            unknown_task=decision.unknown_task,
            hard_case=_tried_hard_case(book, decision.stronger),
        )

    def names_in(
        self, version_id: str, rule_ids: Sequence[str], limit_ids: Sequence[str]
    ) -> tuple[list[str], list[str]]:
        """The names that some rules and limits had in this version of the policy."""
        try:
            policy = self.policies.get(version_id).policy
        except RouterError:
            policy = None
        rules = {rule.id: rule.name for rule in policy.rules} if policy else {}
        limits = {limit.id: limit.name for limit in policy.limits} if policy else {}
        return [rules.get(i, i) for i in rule_ids], [limits.get(i, i) for i in limit_ids]

    def task_traffic(self) -> TaskTraffic:
        """Counted since the active policy is active, without test requests."""
        active = self.policies.active()
        where = DecisionFilter(since=active.activated_at, policy_version_id=active.id)
        with self._parts.read_session() as session:
            requests, unknown, without = log_queries.task_counts(session, where)
        return TaskTraffic(requests=requests, unknown_task=unknown, no_task=without)


def _tried_hard_case(book: rules.Book, stronger: rules.Stronger | None) -> TriedHardCase | None:
    policy = book.settings.policy
    if stronger is None or policy is None:
        return None
    return TriedHardCase(
        rule_name=next(h.name for h in policy.hard_cases if h.id == stronger.rule_id),
        target_id=stronger.candidate.target_id,
        target_name=book.targets[stronger.candidate.target_id].name,
        may_answer=stronger.may_answer,
        reason=stronger.candidate.reason,
    )


def _key(snapshot: Snapshot, key_id: str | None, agent_id: str) -> Key | None:
    if key_id is None:
        return None
    for key in snapshot.bundle.settings.keys:
        if key.id == key_id and key.agent_id == agent_id:
            return key
    raise PolicyNotAllowedError(
        "This key does not belong to the agent, or it does not count any more.",
        next_step="Choose another key.",
    )

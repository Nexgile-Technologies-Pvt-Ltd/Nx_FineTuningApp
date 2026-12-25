"""Asks for a decision before requests go to other models (REG-4, RTR-5).

A person changes where requests go in five ways: a new policy, a move in steps, another usual
model for an agent, another service behind a model that gets requests now, and a router model
that is turned on. Each of them waits for a decision about exactly this change. What takes a
change back never waits: an older policy, a move that is taken back, a hold, and a router model
that is turned off.

The policy is one for the whole workspace, and a decision belongs to a project. So every
project with an agent decides about a new policy, by its own rules: whether the gate is on, and
whether it takes one person or two.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import replace

from nx_gateway.settings import Target

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.registry import (
    GateChange,
    GateDecision,
    GateEvidence,
    GateKind,
    GateOpenError,
    GateRequest,
    GateSubject,
)
from nx_engine.contracts.router import RolloutStep, TargetSpec
from nx_engine.modules.router.agents import Agents
from nx_engine.modules.router.learned_exam import Compared, ExamResult
from nx_engine.modules.router.learned_store import RouterModel
from nx_engine.modules.router.models import AgentRow, TargetRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policies import PolicyDraft
from nx_engine.modules.router.policy import RoutingPolicy
from nx_engine.modules.router.policy_words import first_models
from nx_engine.modules.router.replay import Replay, ReplayCost, ReplayPrices, Replays
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.targets import Targets

#: ``registry`` knows it, and reads from the activity log who wrote this draft.
POLICY = "routing_policy"
DRAFT = "draft"
"""Its ID in the activity log, see ``Policies``."""
MOVE = "routing_move"
AGENT = "routing_agent"
MODEL = "routing_model"
ROUTER_MODEL = "routing_router_model"
DRAFT_SCREEN = "/router/policy/draft"
ROUTER_MODEL_SCREEN = "/router/router-model"
#: The period of the cost in the evidence (proposed).
COST_DAYS = 30
#: More lines than this do not help a person to decide. The screen of the draft has them all.
MOST_LINES = 30
_PLACE = {
    "kind": "Kind",
    "model_id": "Model",
    "base_url": "Address",
    "upstream_model": "Name of the model at the service",
    "region": "Region",
}
"""The fields of a model that say where a request goes, and how they are called."""
_WAY_BACK = GateChange(what="The way back", after="It needs no new decision.")
_COST = f"Cost of the requests of the last {COST_DAYS} days, by the prices of today"


class Approval:
    """Implements ``GateOwner`` for the routing."""

    def __init__(
        self, parts: Parts, agents: Agents, targets: Targets, routing: Routing, replays: Replays
    ) -> None:
        self._parts = parts
        self._agents = agents
        self._targets = targets
        self._routing = routing
        self._replays = replays

    # The five ways

    def of_draft(self, revision: int) -> None:
        """Raises GateOpenError until each project has said yes. Another draft than the one that
        the person saw is refused later, and nobody has to decide about it."""
        draft = self._routing.policies.draft()
        projects = self._projects()
        if draft is None or draft.revision != revision or not projects:
            return
        request = self._about(draft, projects[0])
        self._ask(replace(request, project_id=project) for project in projects)

    def of_move(
        self,
        task: str,
        old: Target,
        new: Target,
        steps: Sequence[RolloutStep],
        earlier: int,
        *,
        by_itself: bool = False,
    ) -> None:
        """One decision for the whole plan. ``earlier`` moves of this task have ended: the same
        plan needs a new decision after somebody took the last one back."""
        plan = [(step.percent, step.min_minutes, step.min_requests) for step in steps]
        request = GateRequest(
            kind=GateKind.ROUTING,
            project_id="",
            line_id=new.line_id,
            title=f"Move the task “{task}” to “{new.name}”, in steps",
            subjects=(
                GateSubject(
                    type=MOVE,
                    id=new.id,
                    name=f"“{task}” from “{old.name}” to “{new.name}”",
                    version=_digest(task, old.id, new.id, plan, earlier, by_itself),
                ),
            ),
            changes=(
                GateChange(
                    what=f"Requests of “{task}”",
                    before=f"“{old.name}”",
                    after=f"“{new.name}”, in steps of "
                    + ", ".join(f"{step.percent}%" for step in steps),
                ),
                GateChange(
                    what="Each next step",
                    after="The app takes it by itself while the limits are kept."
                    if by_itself
                    else "A person takes it.",
                ),
            ),
            evidence=tuple(_tests(task, [new])),
            screen_path="/router/moves",
        )
        self._ask(replace(request, project_id=project) for project in self._projects())

    def of_usual_model(self, agent: AgentRow, model: str | None) -> None:
        """A new agent sends nothing yet, so its first model needs no decision. A yes is for these
        two models in both directions, so that the way back takes one action."""
        if agent.model == model:
            return
        name = self._targets.display_name
        self._ask(
            [
                GateRequest(
                    kind=GateKind.ROUTING,
                    project_id=agent.project_id,
                    title=f"Change the usual model of the agent “{agent.name}”",
                    subjects=(
                        GateSubject(
                            type=AGENT,
                            id=agent.id,
                            name=f"The usual model of “{agent.name}”",
                            version=_digest(sorted(it or "" for it in (agent.model, model))),
                        ),
                    ),
                    changes=(
                        GateChange(
                            what="Requests that no rule of the policy fits",
                            before="No model" if agent.model is None else f"“{name(agent.model)}”",
                            after="No model" if model is None else f"“{name(model)}”",
                        ),
                        _WAY_BACK,
                    ),
                    screen_path="/router",
                )
            ]
        )

    def of_model(self, now: TargetRow, new: TargetSpec) -> None:
        """Another name, price or key changes nothing about where the requests go. The way back
        needs no new decision here either."""
        before = {what: str(getattr(now, name) or "not known") for name, what in _PLACE.items()}
        after = {what: str(getattr(new, name) or "not known") for name, what in _PLACE.items()}
        if before == after:
            return
        request = GateRequest(
            kind=GateKind.ROUTING,
            project_id="",
            title=f"Change where the requests to “{now.name}” go",
            subjects=(
                GateSubject(
                    type=MODEL,
                    id=now.id,
                    name=f"“{now.name}”",
                    version=_digest(sorted((before, after), key=str)),
                ),
            ),
            changes=(
                *(
                    GateChange(what=what, before=before[what], after=after[what])
                    for what in _PLACE.values()
                    if before[what] != after[what]
                ),
                _WAY_BACK,
            ),
            screen_path="/router/models",
        )
        self._ask(replace(request, project_id=project) for project in self._projects())

    def of_router_model(self, model: RouterModel, exams: Sequence[Compared]) -> None:
        """A yes is for this router model and the rules that it beats today. It never changes
        after its training, so it may go off and on again."""
        better = [it for it in exams if it.result is ExamResult.BETTER]
        rules = {it.id: it.name for it in self._routing.policies.active().intact().rules}
        names = {it.target_id: it.name for it in model.models}
        beaten = dict.fromkeys(it.rule_id for it in better)
        request = GateRequest(
            kind=GateKind.ROUTING,
            project_id="",
            line_id=model.line_id,
            title=f"Let a router model choose the models for “{model.task}”",
            subjects=(
                GateSubject(
                    type=ROUTER_MODEL,
                    id=model.id,
                    name=f"The router model for “{model.task}”",
                    version=_digest(model.id, sorted(beaten)),
                ),
            ),
            changes=(
                GateChange(
                    what=f"Requests of “{model.task}”",
                    before="The rule chooses: "
                    + ", ".join(f"“{rules[rule_id]}”" for rule_id in beaten),
                    after="The router model chooses where it is sure, from "
                    + ", ".join(f"“{names[it]}”" for it in _all_models(better)),
                ),
                GateChange(what="The way back", after="Anybody who may decide turns it off."),
            ),
            evidence=tuple(
                GateEvidence(
                    label=f"Exam against “{rules[it.rule_id]}”, with {it.cases:,} cases that it "
                    "had not seen",
                    value=f"{it.router.right:.0%} good answers, and {it.rule.right:.0%} by the rule",
                    is_ok=it.result is ExamResult.BETTER,
                    screen_path=ROUTER_MODEL_SCREEN,
                )
                for it in exams
            ),
            screen_path=ROUTER_MODEL_SCREEN,
        )
        self._ask(replace(request, project_id=project) for project in self._projects())

    def _ask(self, requests: Iterable[GateRequest]) -> None:
        """Every project is asked at once, so that nobody waits for one after the other."""
        waiting: GateOpenError | None = None
        for request in requests:
            try:
                self._parts.gates.require(request)
            except GateOpenError as error:
                waiting = waiting or error
        if waiting is not None:
            raise waiting

    def _projects(self) -> list[str]:
        """Without an agent there is no request that could go to another model."""
        return sorted({row.project_id for row in self._agents.rows()})

    # The owner of the gate

    def refresh(self, request: GateRequest) -> GateRequest | None:
        """The cost stays the one of the day of the question. With each new request it is a
        little different, and then nobody could ever approve what they have just read."""
        if request.subjects[0].type != POLICY:
            return request
        draft = self._routing.policies.draft()
        if draft is None or _digest_of(draft) != request.subjects[0].version:
            return None
        now = self._about(draft, request.project_id, with_cost=False)
        cost = tuple(it for it in request.evidence if it.label == _COST)
        return replace(now, evidence=(*now.evidence, *cost))

    def decided(self, decision: GateDecision) -> None:
        """The person starts the step again. Then it is allowed."""

    # What the person reads

    def _about(self, draft: PolicyDraft, project_id: str, *, with_cost: bool = True) -> GateRequest:
        active = self._routing.policies.active().policy
        found = self._routing.compare(active or RoutingPolicy(), draft.policy)
        lines = [
            *(GateChange(what="A rule of the policy", after=it.text) for it in found.changes),
            *(
                GateChange(what="Requests, by the tests of today", after=it.text)
                for it in found.moves
            ),
        ]
        more = len(lines) - MOST_LINES
        if more > 0:
            rest = GateChange(
                what=f"{more} more changes", after="The page of the draft shows them."
            )
            lines = [*lines[:MOST_LINES], rest]
        book = self._routing.book_of(draft.policy)
        tests: list[GateEvidence] = []
        for task in sorted({it.task for it in found.moves if it.task is not None}):
            models = first_models(book, task, self._parts.clock())
            tests += _tests(task, [book.targets[model] for model in models])
        # Without a policy that is intact, nobody knows what the requests cost as it is.
        if with_cost and active is not None:
            past = self._replays.replay(draft.policy, days=COST_DAYS, prices=ReplayPrices.TODAY)
            tests.append(_cost(past))
        return GateRequest(
            kind=GateKind.ROUTING,
            project_id=project_id,
            title="Use the new routing policy",
            subjects=(
                GateSubject(
                    type=POLICY,
                    id=DRAFT,
                    name="Routing policy, the draft",
                    version=_digest_of(draft),
                ),
            ),
            changes=tuple(lines),
            evidence=tuple(tests),
            screen_path=DRAFT_SCREEN,
        )


def _all_models(exams: Iterable[Compared]) -> list[str]:
    return list(dict.fromkeys(target_id for it in exams for target_id in it.target_ids))


def _tests(task: str, models: Iterable[Target]) -> Iterable[GateEvidence]:
    for model in models:
        proof = next((it for it in model.proofs if it.task == task), None)
        run_id = None if proof is None else proof.evaluation_id
        yield GateEvidence(
            label=f"Tests of “{model.name}” for “{task}”",
            value="No passed test is known" if proof is None else "Passed",
            is_ok=proof is not None,
            ref=run_id,
            screen_path=None if run_id is None else f"/evaluation/runs/{run_id}",
        )


def _cost(past: Replay) -> GateEvidence:
    total = past.total
    if not total.requests:
        value = "There were no requests to compare."
    else:
        value = (
            f"{_amounts(total.then.cost)} as it is, {_amounts(total.draft.cost)} with the draft. "
            f"Requests: {total.requests:,}, and {total.moved:,} of them go to another model."
        )
        if total.refused:
            value += f" {total.refused:,} get no model any more."
        without = max(total.then.cost.unknown_requests, total.draft.cost.unknown_requests)
        if without:
            value += f" {without:,} are left out, because a price is missing."
    return GateEvidence(label=_COST, value=value, screen_path=DRAFT_SCREEN)


def _amounts(cost: ReplayCost) -> str:
    sums: dict[str, Money] = {}
    for amount in (*cost.known, *cost.estimated):
        sums[amount.currency] = sums.get(amount.currency, Money.zero(amount.currency)) + amount
    return (
        " and ".join(f"{it.to_decimal():,.2f} {it.currency}" for it in sums.values()) or "Nothing"
    )


def _digest_of(draft: PolicyDraft) -> str:
    return hashlib.sha256(draft.policy.text().encode()).hexdigest()


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()

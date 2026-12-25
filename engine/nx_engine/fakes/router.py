"""A stand-in for the ``router`` module, with made-up data.

Every name, count, price and time here is invented. Use it to build and test your
module before the real one is there:

    from nx_engine.fakes.router import CLAIMS_TASK, FakeRouter

    router = FakeRouter()
    rows = router.usage(by=[UsageGroup.KIND])

The sample log covers what users meet: requests without a known price, two
currencies, callers that hang up, failures, a fallback and test traffic.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from nx_engine.contracts.router import (
    DEFAULT_LIMIT,
    DEFAULT_STEPS,
    LOCAL_REGION,
    MAX_LIMIT,
    Agent,
    Candidate,
    Decision,
    DecisionEntry,
    DecisionFilter,
    DecisionPage,
    Evidence,
    GatewayState,
    GatewayStatus,
    LatencySummary,
    ModelKind,
    MoveResult,
    Result,
    Rollout,
    RolloutConflictError,
    RolloutState,
    RolloutStep,
    RouteRequest,
    RouterNotFoundError,
    Target,
    TargetInUseError,
    TargetNotAllowedError,
    TargetSpec,
    UsageGroup,
    UsageRow,
    Verdict,
)

IS_FAKE = True

ADDRESS = "http://127.0.0.1:17860"

# The same made-up IDs as in nx_engine.fakes.projects.
CLAIMS_PROJECT_ID = "01900000-0000-7000-8000-000000000001"
SERVICE_PROJECT_ID = "01900000-0000-7000-8000-000000000002"
CLAIMS_LINE_ID = "01900000-0000-7000-8000-000000000011"

CLAIMS_TASK = "claims-triage"

CLAIMS_AGENT_ID = "01900000-0000-7000-8000-000000190001"
SERVICE_AGENT_ID = "01900000-0000-7000-8000-000000190002"

OLD_VERSION_ID = "01900000-0000-7000-8000-000000190101"
NEW_VERSION_ID = "01900000-0000-7000-8000-000000190102"
FAILED_VERSION_ID = "01900000-0000-7000-8000-000000190103"
"""A version that did not pass its tests. ``register_target`` refuses it."""

FRONTIER_TARGET_ID = "01900000-0000-7000-8000-000000190201"
OPEN_TARGET_ID = "01900000-0000-7000-8000-000000190202"
OLD_TARGET_ID = "01900000-0000-7000-8000-000000190203"
NEW_TARGET_ID = "01900000-0000-7000-8000-000000190204"

START = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def _targets() -> list[Target]:
    def target(target_id: str, spec: TargetSpec) -> Target:
        return Target(id=target_id, spec=spec, created_at=START, updated_at=START)

    def tuned(target_id: str, version_id: str, number: int) -> Target:
        return target(
            target_id,
            TargetSpec(
                name=f"Sample: Claims triage v{number} on this computer",
                kind=ModelKind.TUNED,
                base_url=f"http://127.0.0.1:{18000 + number}/v1",
                upstream_model=f"sample-claims-v{number}",
                model_id="sample-open-small",
                line_id=CLAIMS_LINE_ID,
                version_id=version_id,
                region=LOCAL_REGION,
                price_path="own_gpu",
            ),
        )

    return [
        target(
            FRONTIER_TARGET_ID,
            TargetSpec(
                name="Sample: Frontier model",
                kind=ModelKind.FRONTIER,
                base_url="https://frontier.example/v1",
                upstream_model="sample-frontier",
                model_id="sample-frontier",
                region="us",
                price_path="direct",
                secret_name="router/sample-frontier",
            ),
        ),
        target(
            OPEN_TARGET_ID,
            TargetSpec(
                name="Sample: Open model",
                kind=ModelKind.OPEN,
                base_url="https://open.example/v1",
                upstream_model="sample-open",
                model_id="sample-open",
                region="eu",
                price_path=None,
            ),
        ),
        tuned(OLD_TARGET_ID, OLD_VERSION_ID, 1),
        tuned(NEW_TARGET_ID, NEW_VERSION_ID, 2),
    ]


def _agents() -> list[Agent]:
    def agent(agent_id: str, name: str, slug: str, project_id: str) -> Agent:
        return Agent(
            id=agent_id,
            name=name,
            project_id=project_id,
            address=f"{ADDRESS}/agents/{slug}/v1",
            created_at=START,
        )

    return [
        agent(CLAIMS_AGENT_ID, "Sample: Claims agent", "sample-claims", CLAIMS_PROJECT_ID),
        agent(SERVICE_AGENT_ID, "Sample: Service agent", "sample-service", SERVICE_PROJECT_ID),
    ]


class FakeRouter:
    """Keeps everything in memory. No gateway runs, and nothing is sent anywhere."""

    is_fake = True

    def __init__(self, *, with_log: bool = True) -> None:
        self.targets = {t.id: t for t in _targets()}
        self.agents = {a.id: a for a in _agents()}
        self.passed = {OLD_VERSION_ID, NEW_VERSION_ID}
        """Versions whose gate passed. Add your own test version here."""
        self.open_requests: dict[str, int] = {}
        """Set a number for a target ID to play a request that is still running."""
        self.gateway = GatewayStatus(
            state=GatewayState.RUNNING,
            address=ADDRESS,
            reason="The gateway answers on this computer. This is sample data.",
            added_ms_p50=2.0,
            added_ms_p95=6.0,
            measured_requests=200,
        )
        self.rollouts: dict[str, Rollout] = {}
        self._numbers = itertools.count(1)
        self._routes: dict[int, dict[str, str]] = {1: {CLAIMS_TASK: OLD_TARGET_ID}}
        self._policy = 1
        self.entries: list[DecisionEntry] = self._sample_log() if with_log else []

    # The gateway and the agents

    def status(self) -> GatewayStatus:
        return self.gateway

    def get_agent(self, agent_id: str) -> Agent:
        try:
            return self.agents[agent_id]
        except KeyError:
            raise RouterNotFoundError(f"There is no agent with the ID {agent_id}.") from None

    def list_agents(self, project_id: str | None = None) -> list[Agent]:
        return [
            agent
            for agent in self.agents.values()
            if agent.archived_at is None and project_id in (None, agent.project_id)
        ]

    # Models that can answer

    def register_target(self, spec: TargetSpec) -> Target:
        if (spec.kind is ModelKind.TUNED) != (spec.version_id is not None) or (
            (spec.version_id is None) != (spec.line_id is None)
        ):
            raise TargetNotAllowedError(
                "A tuned model needs its line and its version, and no other model has them.",
                next_step="Set line_id and version_id for a tuned model only.",
            )
        if spec.version_id is not None and spec.version_id not in self.passed:
            raise TargetNotAllowedError(f"“{spec.name}” has not passed its tests.")
        now = datetime.now(UTC)
        for old in self.targets.values():
            if spec.version_id is not None and old.spec.version_id == spec.version_id:
                self.targets[old.id] = replace(old, spec=spec, updated_at=now)
                return self.targets[old.id]
        target = Target(id=self._new_id("target"), spec=spec, created_at=now, updated_at=now)
        self.targets[target.id] = target
        return target

    def get_target(self, target_id: str) -> Target:
        try:
            return self.targets[target_id]
        except KeyError:
            raise RouterNotFoundError(f"There is no model with the ID {target_id}.") from None

    def list_targets(self, *, line_id: str | None = None) -> list[Target]:
        return [t for t in self.targets.values() if line_id in (None, t.spec.line_id)]

    def remove_target(self, target_id: str) -> None:
        target = self.get_target(target_id)
        moving = {x for r in self.list_rollouts() for x in (r.from_target_id, r.to_target_id)}
        used = {*self._routes[self._policy].values(), FRONTIER_TARGET_ID, *moving}
        if target_id in used or self.in_flight(target_id):
            raise TargetInUseError(f"“{target.spec.name}” still gets requests.")
        del self.targets[target_id]

    def in_flight(self, target_id: str) -> int:
        self.get_target(target_id)
        return self.open_requests.get(target_id, 0)

    # Decisions

    def decide(self, request: RouteRequest) -> Decision:
        self.get_agent(request.agent_id)
        route = self._routes[self._policy].get(request.task or "")
        order = [x for x in (route, FRONTIER_TARGET_ID) if x is not None]
        candidates: list[Candidate] = []
        chosen: str | None = None
        for target_id in order:
            target = self.targets[target_id]
            verdict, code, reason = Verdict.CHOSEN, "router.first_allowed", "It came first."
            if request.region is not None and target.spec.region not in (
                request.region,
                LOCAL_REGION,
            ):
                verdict = Verdict.REFUSED
                code = "router.region_not_allowed"
                reason = f"The data must stay in “{request.region}”."
            elif chosen is not None:
                verdict, code, reason = Verdict.NOT_NEEDED, "router.later", "Another came first."
            else:
                chosen = target_id
            candidates.append(self._candidate(target, verdict, code, reason, request.task))
        return self._decision(
            request.agent_id,
            request.task if route is not None else None,
            candidates,
            chosen,
        )

    def list_decisions(
        self,
        where: DecisionFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DecisionPage:
        found = sorted(self._select(where), key=lambda e: (e.at, e.id), reverse=True)
        start = int(cursor) if cursor else 0
        end = start + max(1, min(limit, MAX_LIMIT))
        return DecisionPage(
            items=tuple(found[start:end]), next_cursor=str(end) if end < len(found) else None
        )

    def get_decision(self, entry_id: str) -> DecisionEntry:
        for entry in self.entries:
            if entry.id == entry_id:
                return entry
        raise RouterNotFoundError(f"There is no log entry with the ID {entry_id}.")

    def usage(
        self, where: DecisionFilter | None = None, *, by: Sequence[UsageGroup] = ()
    ) -> list[UsageRow]:
        groups: dict[tuple[str | None, ...], list[DecisionEntry]] = {}
        for entry in self._select(where):
            key = (*(_group_value(entry, group) for group in by), entry.currency)
            groups.setdefault(key, []).append(entry)
        return [
            UsageRow(
                keys=dict(zip(by, key[:-1], strict=True)),
                currency=key[-1],
                requests=len(entries),
                failed=sum(e.result in (Result.FAILED, Result.INTERRUPTED) for e in entries),
                cancelled=sum(e.result is Result.CANCELLED for e in entries),
                input_tokens=sum(e.input_tokens or 0 for e in entries),
                cached_input_tokens=sum(e.cached_input_tokens or 0 for e in entries),
                output_tokens=sum(e.output_tokens or 0 for e in entries),
                requests_without_tokens=sum(e.input_tokens is None for e in entries),
                cost_micros=sum(e.cost_micros or 0 for e in entries),
                requests_without_price=sum(e.cost_micros is None for e in entries),
            )
            for key, entries in sorted(groups.items(), key=lambda kv: [x or "" for x in kv[0]])
        ]

    def latency(self, where: DecisionFilter | None = None) -> LatencySummary:
        entries = list(self._select(where))
        first = [e.first_token_ms for e in entries if e.first_token_ms is not None]
        total = [e.total_ms for e in entries if e.total_ms is not None]
        added = [e.added_ms for e in entries if e.added_ms is not None]
        return LatencySummary(
            requests=len(entries),
            first_token_ms_p50=_percentile(first, 50),
            first_token_ms_p95=_percentile(first, 95),
            total_ms_p50=_percentile(total, 50),
            total_ms_p95=_percentile(total, 95),
            added_ms_p50=_percentile(added, 50),
            added_ms_p95=_percentile(added, 95),
        )

    # Moving traffic

    def move_line(self, line_id: str, version_id: str, *, reason: str) -> MoveResult:
        targets = {t.spec.version_id: t for t in self.list_targets(line_id=line_id)}
        if version_id not in targets or version_id not in self.passed:
            raise TargetNotAllowedError(
                f"The version {version_id} has no running model that passed its tests."
            )
        ours = {t.id for t in targets.values()}
        routes = self._routes[self._policy]
        tasks = [task for task, target_id in routes.items() if target_id in ours]
        for task in tasks:
            self._refuse_second_move(task)
        return self._activate(routes | dict.fromkeys(tasks, targets[version_id].id), tasks)

    def return_to(self, policy_version_id: str, *, reason: str) -> MoveResult:
        for number, routes in self._routes.items():
            if _policy_id(number) == policy_version_id:
                now = self._routes[self._policy]
                changed = [task for task in routes if routes[task] != now.get(task)]
                return self._activate(dict(routes), changed)
        raise RouterNotFoundError(f"There is no policy version with the ID {policy_version_id}.")

    def start_rollout(
        self,
        task: str,
        to_target_id: str,
        *,
        reason: str,
        steps: Sequence[RolloutStep] = DEFAULT_STEPS,
    ) -> Rollout:
        self.get_target(to_target_id)
        self._refuse_second_move(task)
        percents = [step.percent for step in steps]
        if not percents or percents != sorted(set(percents)) or percents[-1] != 100:
            raise RolloutConflictError(
                "The steps must grow and end at 100%.", next_step="Correct the steps."
            )
        now = datetime.now(UTC)
        rollout = Rollout(
            id=self._new_id("rollout"),
            task=task,
            from_target_id=self._routes[self._policy].get(task, FRONTIER_TARGET_ID),
            to_target_id=to_target_id,
            steps=tuple(steps),
            step_index=0,
            percent=steps[0].percent,
            state=RolloutState.RUNNING,
            state_reason=reason,
            requests=0,
            errors=0,
            missing_requests=steps[0].min_requests,
            started_at=now,
            step_started_at=now,
        )
        self.rollouts[rollout.id] = rollout
        return self._after_step(rollout)

    def get_rollout(self, rollout_id: str) -> Rollout:
        try:
            return self.rollouts[rollout_id]
        except KeyError:
            raise RouterNotFoundError(f"There is no move with the ID {rollout_id}.") from None

    def list_rollouts(self, *, active_only: bool = True) -> list[Rollout]:
        active = (RolloutState.RUNNING, RolloutState.HELD)
        return [r for r in self.rollouts.values() if not active_only or r.state in active]

    def next_step(
        self, rollout_id: str, *, reason: str | None = None, percent: int | None = None
    ) -> Rollout:
        rollout = self._active(rollout_id)
        if reason is None and (percent is not None or rollout.missing_requests > 0):
            raise RolloutConflictError(
                f"This step still needs {rollout.missing_requests} requests.",
                next_step="Wait, or give a reason to go on now.",
            )
        index = rollout.step_index + 1
        if percent is not None:
            later = [i for i, step in enumerate(rollout.steps) if step.percent == percent]
            if not later or later[0] < index:
                raise RolloutConflictError(
                    f"{percent}% is not a later step of this plan.",
                    next_step="Choose one of the later steps.",
                )
            index = later[0]
        step = rollout.steps[index]
        return self._after_step(
            replace(
                rollout,
                step_index=index,
                percent=step.percent,
                state=RolloutState.RUNNING,
                state_reason=reason or f"Went on to {step.percent}%.",
                requests=0,
                errors=0,
                missing_requests=step.min_requests,
                step_started_at=datetime.now(UTC),
            )
        )

    def hold(self, rollout_id: str, *, reason: str) -> Rollout:
        rollout = replace(self._active(rollout_id), state=RolloutState.HELD, state_reason=reason)
        self.rollouts[rollout_id] = rollout
        return rollout

    def take_back(self, rollout_id: str, *, reason: str) -> Rollout:
        rollout = replace(
            self._active(rollout_id), state=RolloutState.TAKEN_BACK, state_reason=reason, percent=0
        )
        self.rollouts[rollout_id] = rollout
        return rollout

    # Helpers

    def _new_id(self, kind: str) -> str:
        group = {"target": "9201", "rollout": "9202"}[kind]
        return f"01900000-0000-7000-{group}-{next(self._numbers):012d}"

    def _active(self, rollout_id: str) -> Rollout:
        rollout = self.get_rollout(rollout_id)
        if rollout.state not in (RolloutState.RUNNING, RolloutState.HELD):
            raise RolloutConflictError(
                "This move has already ended.", next_step="Start a new one if you need it."
            )
        return rollout

    def _refuse_second_move(self, task: str) -> None:
        if any(r.task == task for r in self.list_rollouts()):
            raise RolloutConflictError(f"The task “{task}” already moves in steps.")

    def _after_step(self, rollout: Rollout) -> Rollout:
        if rollout.percent == 100:
            rollout = replace(rollout, state=RolloutState.FINISHED, missing_requests=0)
            routes = self._routes[self._policy] | {rollout.task: rollout.to_target_id}
            self._activate(routes, [rollout.task])
        self.rollouts[rollout.id] = rollout
        return rollout

    def _activate(self, routes: dict[str, str], tasks: Sequence[str]) -> MoveResult:
        previous = self._policy
        self._policy = max(self._routes) + 1
        self._routes[self._policy] = routes
        return MoveResult(
            policy_version_id=_policy_id(self._policy),
            policy_number=self._policy,
            tasks=tuple(tasks),
            previous_policy_version_id=_policy_id(previous),
        )

    def _candidate(
        self, target: Target, verdict: Verdict, code: str, reason: str, task: str | None
    ) -> Candidate:
        priced = target.spec.price_path is not None
        return Candidate(
            target_id=target.id,
            target_name=target.spec.name,
            kind=target.spec.kind,
            verdict=verdict,
            reason_code=code,
            reason=reason,
            version_id=target.spec.version_id,
            evidence=Evidence(task=task, passed=True, evaluation_id="sample-evaluation")
            if target.spec.version_id is not None and task is not None
            else None,
            estimated_cost_micros=1_000 if priced else None,
            currency="USD" if priced else None,
        )

    def _decision(
        self, agent_id: str, task: str | None, candidates: Iterable[Candidate], chosen: str | None
    ) -> Decision:
        return Decision(
            policy_version_id=_policy_id(self._policy),
            policy_number=self._policy,
            agent_id=agent_id,
            task=task,
            rule_ids=("sample-rule-claims",) if task is not None else ("sample-default",),
            candidates=tuple(candidates),
            reason="Sample: the first allowed model was used."
            if chosen is not None
            else "Sample: no model is allowed for this request.",
            target_id=chosen,
        )

    def _select(self, where: DecisionFilter | None) -> Iterable[DecisionEntry]:
        w = where or DecisionFilter()
        for e in self.entries:
            if (
                (w.include_tests or not e.is_test)
                and (w.since is None or e.at >= w.since)
                and (w.until is None or e.at < w.until)
                and w.project_id in (None, e.project_id)
                and w.agent_id in (None, e.decision.agent_id)
                and w.task in (None, e.decision.task)
                and w.line_id in (None, e.line_id)
                and w.version_id in (None, e.version_id)
                and w.target_id in (None, e.decision.target_id)
                and (not w.results or e.result in w.results)
            ):
                yield e

    def _sample_log(self) -> list[DecisionEntry]:
        """200 entries, one every three hours from START. The same each time."""
        order = (OLD_TARGET_ID, OLD_TARGET_ID, FRONTIER_TARGET_ID, OLD_TARGET_ID, OPEN_TARGET_ID)
        entries = []
        for n in range(200):
            target = self.targets[order[n % len(order)]]
            tuned = target.spec.kind is ModelKind.TUNED
            service = target.id == OPEN_TARGET_ID
            result = Result.ANSWERED
            if n % 41 == 7:
                result = Result.CANCELLED
            elif n % 50 == 11:
                result = Result.FAILED
            elif n % 25 == 2:
                result = Result.ANSWERED_BY_FALLBACK
            done = result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK)
            input_tokens = 800 + 10 * (n % 7)
            output_tokens = 100 + 5 * (n % 11)
            # Made-up prices in millionths for each token.
            rate_in, rate_out = (1, 2) if tuned else (4, 20)
            priced = done and target.spec.price_path is not None
            agent_id = SERVICE_AGENT_ID if service else CLAIMS_AGENT_ID
            task = CLAIMS_TASK if tuned else None
            wait = 120.0 + 3 * (n % 13) if tuned else 420.0 + 9 * (n % 17)
            candidate = self._candidate(
                target, Verdict.CHOSEN, "router.first_allowed", "It came first.", task
            )
            entries.append(
                DecisionEntry(
                    id=f"01900000-0000-7000-9200-{n:012d}",
                    at=START + timedelta(hours=3 * n),
                    decision=self._decision(agent_id, task, [candidate], target.id),
                    result=result,
                    project_id=SERVICE_PROJECT_ID if service else CLAIMS_PROJECT_ID,
                    line_id=target.spec.line_id,
                    version_id=target.spec.version_id,
                    kind=target.spec.kind,
                    error_code="router.model_unavailable" if result is Result.FAILED else None,
                    input_tokens=input_tokens if done else None,
                    cached_input_tokens=200 if done and not tuned else None,
                    output_tokens=output_tokens if done else None,
                    cost_micros=input_tokens * rate_in + output_tokens * rate_out
                    if priced
                    else None,
                    currency=("EUR" if n % 30 == 12 else "USD") if priced else None,
                    first_token_ms=wait if done else None,
                    total_ms=wait * 4,
                    added_ms=2.0 + (n % 5),
                    streamed=n % 2 == 0,
                    is_test=n % 33 == 0,
                )
            )
        return entries


def _policy_id(number: int) -> str:
    return f"01900000-0000-7000-9300-{number:012d}"


def _group_value(entry: DecisionEntry, group: UsageGroup) -> str | None:
    match group:
        case UsageGroup.PROJECT:
            return entry.project_id
        case UsageGroup.AGENT:
            return entry.decision.agent_id
        case UsageGroup.TASK:
            return entry.decision.task
        case UsageGroup.LINE:
            return entry.line_id
        case UsageGroup.VERSION:
            return entry.version_id
        case UsageGroup.TARGET:
            return entry.decision.target_id
        case UsageGroup.KIND:
            return entry.kind


def _percentile(values: list[float], percent: int) -> float | None:
    """The nearest rank, so the answer is always a value that was measured."""
    if not values:
        return None
    return sorted(values)[max(0, math.ceil(len(values) * percent / 100) - 1)]

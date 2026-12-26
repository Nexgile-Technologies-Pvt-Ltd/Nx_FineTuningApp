"""What `router` does.

The gateway is a process of its own. This service keeps the agents, the models and the
log in the workspace, and sends the gateway its settings each time something changes.
"""

from __future__ import annotations

import atexit
import logging
import os
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from nx_gateway.budgets import first_answer
from nx_gateway.ids import Digests
from nx_gateway.settings import DEFAULT_PORT, Listen

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.llm import CancelToken
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.registry import GateKind, Gates, Registry
from nx_engine.contracts.router import (
    DEFAULT_LIMIT,
    DEFAULT_STEPS,
    TOPIC_DECISIONS_LOGGED,
    TOPIC_GATEWAY_CHANGED,
    TOPIC_POLICY_ACTIVATED,
    Agent,
    Decision,
    DecisionEntry,
    DecisionFilter,
    DecisionPage,
    GatewayState,
    GatewayStatus,
    LatencySummary,
    Result,
    Rollout,
    RolloutStep,
    Router,
    RouteRequest,
    RouterError,
    Target,
    TargetInUseError,
    TargetSpec,
    TargetUse,
    UsageGroup,
    UsageRow,
)
from nx_engine.contracts.security import (
    AuditCategory,
    EgressPurpose,
    SecretNeedsEntryError,
    SecretNotFoundError,
    SecretStoreLockedError,
    SecretStoreUnavailableError,
    Security,
)
from nx_engine.contracts.serving import (
    ENDPOINT_CHANGED_TOPIC,
    OUTSIDE_CHANGED_TOPIC,
    ROUTE_CHANGED_TOPIC,
    RequestOutcome,
    RequestRecord,
    Serving,
)
from nx_engine.contracts.traces import Traces
from nx_engine.core import db, events, gateways, host
from nx_engine.core import registry as modules
from nx_engine.modules.router.agents import Agents, AgentValues, KeyInfo, KeyValues, as_agent
from nx_engine.modules.router.approval import Approval
from nx_engine.modules.router.asking import Asking
from nx_engine.modules.router.budgets import GatewayBudgets
from nx_engine.modules.router.confidence import ConfidenceChecks
from nx_engine.modules.router.copies import delivery_of
from nx_engine.modules.router.decision_log import DecisionLog
from nx_engine.modules.router.hard_stats import TaskHardCases, task_hard_cases
from nx_engine.modules.router.learned import LearnedModels
from nx_engine.modules.router.learned_store import LearnedStore
from nx_engine.modules.router.ledger import LedgerLink
from nx_engine.modules.router.link import (
    GatewayLink,
    GatewayUnreachableError,
    LinkOptions,
    NoGatewayError,
    SettingsNotTakenError,
    address_for_agents,
)
from nx_engine.modules.router.log_history import DEFAULT_DAYS, LogHistory
from nx_engine.modules.router.log_keeper import LogKeeper
from nx_engine.modules.router.log_queries import KeyUse
from nx_engine.modules.router.log_sums import LogSums
from nx_engine.modules.router.model_results import ModelResults
from nx_engine.modules.router.model_servers import ModelServers
from nx_engine.modules.router.models import GATEWAY_ROW, GatewayRow
from nx_engine.modules.router.own_gpus import GpuPlan
from nx_engine.modules.router.parts import Parts, later
from nx_engine.modules.router.policies import PolicyNotAllowedError, PolicyVersion
from nx_engine.modules.router.price_paths import PricePaths
from nx_engine.modules.router.replay import Replays
from nx_engine.modules.router.rollout_proposals import Proposal, propose
from nx_engine.modules.router.rollout_store import SAYS_NOTHING_ABOUT_THE_MODEL, RolloutStore
from nx_engine.modules.router.rollout_watch import RolloutWatch
from nx_engine.modules.router.rollouts import Rollouts
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.scoring import Scoring
from nx_engine.modules.router.shadow_store import TOPIC_SHADOW_CHANGED, ShadowStore
from nx_engine.modules.router.shadows import Shadows
from nx_engine.modules.router.share_alerts import ShareAlerts
from nx_engine.modules.router.share_watch import ShareWatch
from nx_engine.modules.router.snapshot import Snapshot
from nx_engine.modules.router.targets import Targets, checked_spec

# The jobs have to be known before one of them can start.
from nx_engine.modules.router import tasks as tasks  # isort: skip

log = logging.getLogger(__name__)

CONTROL_TOKEN = "router/gateway/control_token"
FIRST_TIDY_SECONDS = 60.0
TIDY_SECONDS = 3600.0
LOOK_SECONDS = 2.0
LEDGER_RETRY_SECONDS = 10.0
PROFILE_SECONDS = 10.0
WATCH_SECONDS = 60.0

_service: RouterService | None = None


def create() -> Router:
    """The router of the open workspace. It does not start the gateway, see ``start``."""
    global _service
    security = later(lambda: modules.get(Security))
    _service = RouterService(
        Parts(
            session=db.session,
            read_session=db.read_session,
            projects=later(lambda: modules.get(Projects)),
            serving=later(lambda: modules.get(Serving)),
            registry=later(lambda: modules.get(Registry)),
            gates=later(lambda: modules.get(Gates)),
            catalogue=later(lambda: modules.get(Catalogue)),
            pricing=later(lambda: modules.get(Pricing)),
            evaluation=later(lambda: modules.get(Evaluation)),
            datasets=later(lambda: modules.get(Datasets)),
            cost=later(lambda: modules.get(Cost)),
            security=security,
            traces=later(lambda: modules.get(Traces)),
            publish=publish,
            folder=lambda: host.workspace().folder / "gateway",
        )
    )
    return _service


def current() -> RouterService:
    """The same router with everything that the screens need."""
    router = modules.get(Router)
    if not isinstance(router, RouterService):
        raise RouterError("The router is not switched on in this version of the app.")
    return router


def start() -> None:
    """Start the gateway if it has agents. Called when the workspace opens."""
    router = current()
    modules.get(Security).retention.register(router.log_keeper)
    modules.get(Gates).provide_owner(GateKind.ROUTING, router.approval)
    router.start_if_used()


def stop() -> None:
    """Called when the app closes in the normal way."""
    if _service is not None:
        _service.stop()


def publish(topic: str, data: Mapping[str, object]) -> None:
    """Tell the screens and the other modules. New entries of the log come all the time, so
    only the newest of these messages goes out and none is saved."""
    latest = {TOPIC_DECISIONS_LOGGED: "log", TOPIC_SHADOW_CHANGED: "shadows"}.get(topic)
    events.publish(topic, data, latest=latest)


def _outcome_without_answer(code: str | None) -> RequestOutcome:
    """A wrong or too long request, or one that a guardrail stopped, is no error of the model."""
    wrong = code in ("router.model_refused_request", "router.request_too_long")
    return RequestOutcome.REFUSED if wrong else RequestOutcome.ERROR


class RouterService:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts
        self.agents = Agents(parts)
        self.targets = Targets(parts)
        self.rollout_store = RolloutStore(parts)
        self.shadow_store = ShadowStore(parts)
        self.servers = ModelServers(parts, self.targets, self._in_flight)
        self.ledger = LedgerLink(parts)
        self.learned_store = LearnedStore(parts)
        self.routing = Routing(
            parts,
            self.agents,
            self.targets,
            self.rollout_store,
            self.shadow_store,
            GatewayBudgets(parts, self.ledger.counted),
            self.learned_store,
        )
        rollout_watch = RolloutWatch(parts)
        self.replays = Replays(parts, self.routing, ModelResults(parts, self.targets))
        self.approval = Approval(parts, self.agents, self.targets, self.routing, self.replays)
        self.rollouts = Rollouts(
            parts,
            self.rollout_store,
            self.targets,
            self.routing,
            self.servers,
            rollout_watch,
            self.approval,
            changed=self.changed,
            log_problem=self._log_problem,
        )
        self.shadows = Shadows(
            parts,
            self.shadow_store,
            self.routing,
            self.rollouts,
            self.servers,
            changed=self.changed,
        )
        self.scoring = Scoring(
            parts, self.shadow_store, rollout_watch, self.rollouts.line_of, self._take_texts
        )
        self.share_alerts = ShareAlerts(parts, self.changed)
        self.share_watch = ShareWatch(parts, self.share_alerts)
        self.log = DecisionLog(
            parts,
            self.rollout_store.count,
            self.share_watch.count,
            shadows=self.shadow_store.count,
        )
        self.price_paths = PricePaths(parts, self.targets, self.routing, self.log)
        self.history = LogHistory(parts)
        self.sums = LogSums(parts)
        self.log_keeper = LogKeeper(parts)
        self.asking = Asking(parts, self.targets, self._ask)
        self.confidence = ConfidenceChecks(parts, self.routing, self.asking)
        self.learned = LearnedModels(
            parts,
            self.learned_store,
            self.routing,
            self.targets,
            self.approval,
            changed=self.changed,
        )
        self._stopping = threading.Event()
        self._new_entries = threading.Event()
        self._cancel_scores = CancelToken()
        self.ledger_problem: str | None = None
        """Why the ledger does not take the latest requests."""
        self._link: GatewayLink | None = None
        self._stop_listening: Callable[[], None] = lambda: None
        self._lock = threading.Lock()

    # The gateway

    def start_if_used(self) -> None:
        """Without an agent nobody can ask the gateway. Then the app opens no port."""
        if gateways.door() is not None or self._link is not None or self.agents.rows():
            self.start()

    def start(self) -> None:
        """Returns at once. The gateway starts in the background."""
        with self._lock:
            if self._link is None:
                self._listen()
                self._link = GatewayLink(
                    self._link_options(),
                    build=lambda: self.snapshot().bundle,
                    entries=self,
                    take_copies=lambda found: self._parts.traces.take(delivery_of(found)),
                )
                # For an engine that ends without closing the workspace first.
                atexit.register(self.stop)
                self._stopping.clear()
                self._cancel_scores = CancelToken()
                threading.Thread(target=self._tidy, name="router_tidy", daemon=True).start()
                threading.Thread(target=self._look_after, name="router_moves", daemon=True).start()
                threading.Thread(
                    target=self._keep_ledger, name="router_ledger", daemon=True
                ).start()
                threading.Thread(
                    target=self._keep_profiles, name="router_profiles", daemon=True
                ).start()
                threading.Thread(target=self._keep_watch, name="router_watch", daemon=True).start()
                threading.Thread(target=self._score, name="router_scores", daemon=True).start()
                # ``serving`` has switched a line, or one of its endpoints is ready or gone.
                self._stop_listening = self._parts.listen(
                    (ROUTE_CHANGED_TOPIC, ENDPOINT_CHANGED_TOPIC, OUTSIDE_CHANGED_TOPIC),
                    self._serving_changed,
                )
            self._link.start()

    def stop(self) -> None:
        with self._lock:
            link, self._link = self._link, None
        if link is not None:
            self._stop_listening()
            self._stopping.set()
            self._new_entries.set()
            self._cancel_scores.cancel()
            atexit.unregister(self.stop)
            link.stop()

    def _serving_changed(self, _: object) -> None:
        """A version that somebody has just taken back must not answer for long."""
        if (link := self._link) is not None:
            link.look_now()

    def _tidy(self) -> None:
        """Sum up old log entries now and then. It waits first, because the start of the app
        has more important work."""
        stopping, wait = self._stopping, FIRST_TIDY_SECONDS
        while not stopping.wait(wait):
            wait = TIDY_SECONDS
            try:
                self.share_watch.forget_old()
                self.history.summarise(may_go_on=lambda: not stopping.is_set())
            except Exception:
                log.exception("Old entries of the decision log could not be summarised")

    def _look_after(self) -> None:
        """Moves in steps need a look now and then: the new model is ready, or it failed."""
        stopping = self._stopping
        while not stopping.wait(LOOK_SECONDS):
            try:
                self.rollouts.look_after()
            except Exception:
                log.exception("The moves in steps could not be looked after")
            try:
                self.shadows.look_after()
            except Exception:
                log.exception("The shadows could not be looked after")

    def _keep_ledger(self) -> None:
        """The ledger gets each request shortly after its end. The log does not wait for it."""
        stopping = self._stopping
        while not stopping.is_set():
            self._new_entries.clear()
            try:
                self.ledger.catch_up()
                self.ledger_problem = None
            except Exception as error:
                if stopping.is_set():
                    return
                if self.ledger_problem is None:
                    log.exception("The ledger does not take the costs of the requests")
                self.ledger_problem = getattr(error, "detail", None) or "Look at the log file."
                stopping.wait(LEDGER_RETRY_SECONDS)
            try:
                self.sums.catch_up(may_go_on=lambda: not stopping.is_set())
            except Exception:
                log.exception("The log has no new running sums. Its totals are right, and slower")
            self._new_entries.wait(LOOK_SECONDS)

    def _keep_profiles(self) -> None:
        """A rule can ask for questions that are unlike the training data. Reading this data
        takes some seconds, so no request and no screen waits for it."""
        while not self._stopping.wait(PROFILE_SECONDS):
            try:
                self.learn_profiles()
            except Exception:
                log.exception("The training data could not be looked at")

    def _keep_watch(self) -> None:
        """The share of the expensive models, see ``ShareWatch``."""
        while not self._stopping.wait(WATCH_SECONDS):
            try:
                self.share_watch.look()
            except Exception:
                log.exception("The share of the expensive models could not be watched")

    def _score(self) -> None:
        """Each score asks two models, so it takes seconds, and nothing else waits for it."""
        while not self._stopping.wait(LOOK_SECONDS):
            try:
                shadows, moves = self.shadow_store.active(), self.rollout_store.active()
                if any(s.is_scored for s in shadows) or any(m.sample_percent for m in moves):
                    self.scoring.work(self._stopping, self._cancel_scores)
            except Exception:
                log.exception("Live answers could not be scored")

    def _take_texts(self, most: int) -> list[dict[str, Any]]:
        if self._link is None:
            return []
        try:
            return self._link.take_shadow_texts(most)
        except GatewayUnreachableError:
            return []

    def _log_problem(self) -> str | None:
        """Why nobody knows now how the latest requests went."""
        status = self.status()
        if status.state is not GatewayState.RUNNING:
            return status.reason or "The gateway does not run."
        return self.ledger_problem

    def learn_profiles(self) -> None:
        if self.routing.asks_for_profiles() and self.targets.learn_profiles():
            self.changed()

    def _link_options(self) -> LinkOptions:
        egress = self._parts.security.egress
        environment = {k: v for k, v in os.environ.items() if not k.startswith("NX_ENGINE_")}
        return LinkOptions(
            folder=self._parts.folder(),
            token=self._control_token(),
            environment=environment | dict(egress.worker_environment()),
            client=lambda: egress.client(EgressPurpose.LOCAL_PROCESS),
        )

    def _control_token(self) -> str:
        """Kept, so that the next start of the engine can still talk to this gateway."""
        store = self._parts.security.secrets
        try:
            return store.get(CONTROL_TOKEN).reveal()
        except (SecretNotFoundError, SecretNeedsEntryError):
            pass
        except (SecretStoreLockedError, SecretStoreUnavailableError):
            log.warning("The control token of the gateway only counts until the app closes")
            return secrets.token_urlsafe(32)
        token = secrets.token_urlsafe(32)
        label = "Control token of the gateway, made by the app"
        try:
            store.put(CONTROL_TOKEN, token, label=label)
        except (SecretStoreLockedError, SecretStoreUnavailableError):
            # The app made this token itself. Without a store, the next engine starts a new
            # gateway instead of taking over the running one.
            store.put(CONTROL_TOKEN, token, label=label, session_only=True)
        return token

    def _listen(self) -> Listen:
        with self._parts.read_session() as session:
            row = session.get(GatewayRow, GATEWAY_ROW)
        if row is None:
            with self._parts.session() as session:
                row = session.get(GatewayRow, GATEWAY_ROW) or GatewayRow(
                    id=GATEWAY_ROW,
                    port=DEFAULT_PORT,
                    network_access=False,
                    log_number=0,
                    lost_entries=0,
                    log_days=DEFAULT_DAYS,
                )
                session.add(row)
        return Listen(port=row.port, network_access=row.network_access)

    def change_listen(self, port: int, network_access: bool) -> GatewayStatus:
        wanted = Listen(port=port, network_access=network_access)
        before = self._listen()
        if wanted != before:
            with self._parts.session() as session:
                row = session.get_one(GatewayRow, GATEWAY_ROW)
                row.port, row.network_access = port, network_access
                self._parts.security.audit.record(
                    "router.gateway_changed",
                    "gateway",
                    "gateway",
                    {
                        "port": port,
                        "network_access": network_access,
                        "port_before": before.port,
                        "network_access_before": before.network_access,
                    },
                    category=AuditCategory.SECURITY,
                    session=session,
                )
            self.changed()
        return self.status()

    def status(self) -> GatewayStatus:
        listen = self._listen()
        if self._link is None:
            has_agents = bool(self.agents.rows())
            return GatewayLink.not_started(listen.port, listen.network_access, has_agents)
        return self._link.status(listen.port, listen.network_access)

    def changed(self) -> None:
        """Something changed that the gateway has to know. It knows it when this returns,
        or as soon as it answers again."""
        self._parts.publish(TOPIC_GATEWAY_CHANGED, {})
        if self._link is not None:
            try:
                self._link.push()
            except (GatewayUnreachableError, SettingsNotTakenError) as error:
                log.warning("The gateway has not taken the change yet: %s", error)

    def now(self) -> datetime:
        return self._parts.clock()

    def snapshot(self) -> Snapshot:
        return self.routing.snapshot(self._listen())

    # Entries of the gateway

    def position(self) -> tuple[str | None, int]:
        return self.log.position()

    def store(self, instance: str, entries: Sequence[Mapping[str, Any]]) -> None:
        new = self.log.store(instance, entries)
        if not new:
            return
        self._new_entries.set()
        self._parts.publish(TOPIC_DECISIONS_LOGGED, {"count": len(new)})
        for entry in new:
            self._report(entry)

    def _report(self, entry: Mapping[str, Any]) -> None:
        """Tell `serving` how its models did. The log is already safe."""
        shared = {"at": datetime.fromisoformat(entry["at"]), "agent": entry["agent_id"]}
        records = [
            RequestRecord(
                **shared,
                endpoint_id=failed["endpoint_id"],
                first_token_ms=None,
                total_ms=failed["total_ms"],
                outcome=_outcome_without_answer(failed["error_code"]),
            )
            for failed in entry.get("failed_models", ())
            if failed["endpoint_id"] is not None
            and failed["error_code"] not in SAYS_NOTHING_ABOUT_THE_MODEL
        ]
        if (first := first_answer(entry.get("details"))) is not None and first[
            "endpoint_id"
        ] is not None:
            # It answered well for its part. A stronger model had to answer the hard case.
            records.append(
                RequestRecord(
                    **shared,
                    endpoint_id=first["endpoint_id"],
                    first_token_ms=None,
                    total_ms=first["total_ms"],
                    input_tokens=first["input_tokens"],
                    output_tokens=first["output_tokens"],
                    outcome=RequestOutcome.OK,
                )
            )
        asked_before = {failed["target_id"] for failed in entry.get("failed_models", ())}
        if (
            entry["endpoint_id"] is not None
            and entry["target_id"] not in asked_before
            and entry["error_code"] not in SAYS_NOTHING_ABOUT_THE_MODEL
        ):
            outcomes = {
                Result.ANSWERED: RequestOutcome.OK,
                Result.ANSWERED_BY_FALLBACK: RequestOutcome.OK,
                Result.CANCELLED: RequestOutcome.CANCELLED,
            }
            records.append(
                RequestRecord(
                    **shared,
                    endpoint_id=entry["endpoint_id"],
                    first_token_ms=entry["first_token_ms"],
                    total_ms=entry["total_ms"],
                    input_tokens=entry["input_tokens"],
                    output_tokens=entry["output_tokens"],
                    outcome=outcomes.get(Result(entry["result"]))
                    or _outcome_without_answer(entry["error_code"]),
                )
            )
        for record in records:
            try:
                self._parts.serving.record_request(record)
            except Exception:
                log.exception("The figures of a request could not be handed to serving")

    # The policy

    def activate_draft(self, *, revision: int, reason: str) -> PolicyVersion:
        """The gateway uses it for each new request when this returns. Raises GateOpenError while
        a decision about this draft is missing."""
        self.routing.check_draft(revision)
        self.approval.of_draft(revision)
        return self._activated(self.routing.activate_draft(revision=revision, reason=reason))

    def return_to(self, version_id: str, *, reason: str = "") -> PolicyVersion:
        return self._activated(self.routing.return_to(version_id, reason=reason))

    def _activated(self, version: PolicyVersion) -> PolicyVersion:
        self._parts.publish(
            TOPIC_POLICY_ACTIVATED, {"policy_version_id": version.id, "number": version.number}
        )
        self.changed()
        return version

    # The contract: agents

    def get_agent(self, agent_id: str) -> Agent:
        return as_agent(self.agents.get(agent_id), self._address())

    def list_agents(self, project_id: str | None = None) -> list[Agent]:
        address = self._address()
        return [as_agent(row, address) for row in self.agents.rows(project_id)]

    def _address(self) -> str:
        return address_for_agents(self._listen().port)

    def add_agent(self, project_id: str, values: AgentValues) -> Agent:
        self._check_model(values.model)
        row = self.agents.add(project_id, values)
        self.changed()
        return as_agent(row, self._address())

    def change_agent(self, agent_id: str, values: AgentValues) -> Agent:
        self._check_model(values.model)
        self.approval.of_usual_model(self.agents.get(agent_id), values.model)
        row = self.agents.change(agent_id, values)
        self.changed()
        return as_agent(row, self._address())

    def archive_agent(self, agent_id: str) -> None:
        self.agents.archive(agent_id)
        self.changed()

    def add_key(
        self, agent_id: str, values: KeyValues | None = None, *, is_test: bool = False
    ) -> tuple[KeyInfo, str]:
        """With tasks, the key is for these tasks only, whatever its agent says."""
        values = values or KeyValues()
        self._check_tasks(values.tasks)
        issued = self.agents.add_key(agent_id, values, is_test=is_test)
        self.changed()
        return issued

    def change_key(self, key_id: str, values: KeyValues) -> KeyInfo:
        self._check_tasks(values.tasks)
        info = self.agents.change_key(key_id, values)
        self.changed()
        return info

    def replace_key(
        self, key_id: str, *, overlap: timedelta, expires_at: datetime | None = None
    ) -> tuple[KeyInfo, str]:
        issued = self.agents.replace_key(key_id, overlap=overlap, expires_at=expires_at)
        self.changed()
        return issued

    def _check_tasks(self, tasks: Sequence[str] | None) -> None:
        if tasks is None:
            return
        known = {t.name for t in self.routing.policies.active().intact().tasks}
        if not tasks or not set(tasks) <= known:
            raise PolicyNotAllowedError(
                "A key can only be for tasks that the active policy knows.",
                next_step="Choose at least one task from the list.",
            )

    def revoke_key(self, key_id: str) -> KeyInfo:
        info = self.agents.revoke_key(key_id)
        self.changed()
        return info

    def _check_model(self, model: str | None) -> None:
        """It has to exist. It may be switched off or not ready."""
        if model is not None:
            self.targets.require(model)

    def lines(self, project_id: str) -> Sequence[ModelLine]:
        return self._parts.projects.list_lines(project_id)

    # The contract: models

    def register_target(self, spec: TargetSpec, *, target_id: str | None = None) -> Target:
        now = self.targets.row(target_id) if target_id is not None else None
        if now is not None and self.snapshot().gets_requests(now.id):
            self.approval.of_model(now, checked_spec(spec))
        target = self.targets.register(spec, target_id)
        self.changed()
        return target

    def set_own_gpus(self, plan_id: str, plan: GpuPlan | None) -> None:
        """What GPUs cost that are paid by the hour. ``plan_id`` is ``local`` for this
        computer, or the ID of a model with a way of buying that starts with own_gpu."""
        if plan is None:
            self.targets.gpus.remove(plan_id)
        else:
            self.targets.gpus.save(plan_id, plan)
        self.targets.forget_checks()
        self.changed()

    def set_target_key(self, target_id: str, key: str, *, session_only: bool = False) -> None:
        """The key of the service. It goes into the store of the operating system."""
        target = self.targets.get(target_id)
        name = f"router/{target_id}/api_key"
        self._parts.security.secrets.put(
            name,
            key,
            label=f"Key of the model service “{target.name}”",
            screen_path="/router/models",
            session_only=session_only,
        )
        self.targets.set_secret_name(target_id, name)
        self.changed()

    def get_target(self, target_id: str) -> Target:
        return self.targets.get(target_id)

    def list_targets(self, *, line_id: str | None = None) -> list[Target]:
        return self.targets.every(line_id)

    def remove_target(self, target_id: str) -> None:
        target = self.targets.get(target_id)
        if not self.target_use(target_id).can_stop:
            raise TargetInUseError(f"“{target.name}” still gets requests.")
        self.targets.remove(target_id)
        self._parts.security.secrets.delete(f"router/{target_id}/api_key")
        self.changed()

    def target_use(self, target_id: str) -> TargetUse:
        self.targets.get(target_id)
        in_flight = self._in_flight(target_id)
        if in_flight is None:
            log.warning("The gateway does not answer, so its open requests are not known")
        return TargetUse(
            target_id=target_id,
            gets_new_requests=self.snapshot().gets_requests(target_id),
            in_flight=in_flight or 0,
        )

    def _in_flight(self, target_id: str) -> int | None:
        """The open requests of this model, or None when the gateway does not answer."""
        if self._link is None:
            return 0
        try:
            # First make sure that the gateway knows the latest routes.
            self._link.push()
            found: int = self._link.raw_status()["in_flight"].get(target_id, 0)
        except (GatewayUnreachableError, SettingsNotTakenError):
            return None
        return found

    def _ask(self, target_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """A question of the app itself, see ``Asking``."""
        try:
            if self._link is None:
                raise GatewayUnreachableError("The gateway is not started yet.")
            self._link.push()
            return self._link.ask(target_id, payload)
        except (GatewayUnreachableError, SettingsNotTakenError) as error:
            raise NoGatewayError(f"The app could not ask the model. {error}") from None

    # The contract: decisions

    def decide(self, request: RouteRequest) -> Decision:
        return self.routing.try_out(request).decision

    def list_decisions(
        self,
        where: DecisionFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DecisionPage:
        return self.log.page(where, cursor=cursor, limit=limit)

    def get_decision(self, entry_id: str) -> DecisionEntry:
        return self.log.get(entry_id)

    def digest_of_user(self, value: str) -> str:
        """How the log writes this person. So one can look for them without their ID."""
        return Digests(self._control_token()).user(value)

    def digest_of_conversation(self, value: str) -> str:
        return Digests(self._control_token()).conversation(value)

    def usage(
        self, where: DecisionFilter | None = None, *, by: Sequence[UsageGroup] = ()
    ) -> list[UsageRow]:
        return self.log.usage(where, by)

    def use_of_keys(self, agent_id: str, *, days: int) -> list[KeyUse]:
        """What came with each key of an agent in the last days, tests included."""
        agent = self.get_agent(agent_id)
        since = self._parts.clock() - timedelta(days=days)
        # Not by agent: a gateway in front uses its key for the requests of others.
        return self.log.use_of_keys([key.id for key in self.agents.keys(agent.id)], since)

    def hard_cases(self, *, days: int) -> list[TaskHardCases]:
        """For each task: how many requests went to a stronger model, why, and at what cost."""
        since = self._parts.clock() - timedelta(days=days)
        policy = self.routing.policies.active().policy
        with self._parts.read_session() as session:
            return task_hard_cases(session, policy, since)

    def latency(self, where: DecisionFilter | None = None) -> LatencySummary:
        return self.log.latency(where)

    # The contract: moving traffic (E19.4)

    def propose_limits(
        self, task: str, to_target_id: str, from_target_id: str | None = None
    ) -> Proposal:
        rollouts = self.rollouts
        return propose(self._parts, self.routing, rollouts, task, to_target_id, from_target_id)

    def start_rollout(
        self,
        task: str,
        to_target_id: str,
        *,
        reason: str,
        steps: Sequence[RolloutStep] = DEFAULT_STEPS,
        from_target_id: str | None = None,
    ) -> Rollout:
        return self.rollouts.start(
            task, to_target_id, reason=reason, steps=steps, from_target_id=from_target_id
        ).as_rollout()

    def get_rollout(self, rollout_id: str) -> Rollout:
        return self.rollout_store.get(rollout_id).as_rollout()

    def list_rollouts(self, *, active_only: bool = True) -> list[Rollout]:
        store = self.rollout_store
        return [m.as_rollout() for m in (store.active() if active_only else store.every())]

    def next_step(
        self, rollout_id: str, *, reason: str | None = None, percent: int | None = None
    ) -> Rollout:
        return self.rollouts.next_step(rollout_id, reason=reason, percent=percent).as_rollout()

    def hold(self, rollout_id: str, *, reason: str) -> Rollout:
        return self.rollouts.hold(rollout_id, reason=reason).as_rollout()

    def take_back(self, rollout_id: str, *, reason: str) -> Rollout:
        return self.rollouts.take_back(rollout_id, reason=reason).as_rollout()

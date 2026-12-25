"""The real catalogue: the installed file, the user's rules and approvals, and the gate."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

from nx_engine.contracts.catalogue import (
    Catalogue,
    CatalogueError,
    DecisionCode,
    Fact,
    FetchEstimate,
    LicenceClass,
    LicenceDecision,
    LicenceStep,
    LocalModel,
    ModelEntry,
    ModelKind,
    ModelUse,
    Purpose,
    RunsHereAnswer,
    UnknownModelError,
)
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import Registry, RegistryError, TeacherRef
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import LOCAL_USER, AuditCategory, Security
from nx_engine.contracts.training import Training
from nx_engine.core import db, events, host, jobs, registry
from nx_engine.core.ids import new_id
from nx_engine.modules.catalogue import search, store
from nx_engine.modules.catalogue.approvals import Approvals, DocumentStore
from nx_engine.modules.catalogue.documents import ArtifactDocuments
from nx_engine.modules.catalogue.gate import (
    SHAPES_TRAINING_DATA,
    Situation,
    decide,
    refuse_unknown,
    terms_of,
)
from nx_engine.modules.catalogue.installed import InstalledCatalogue, load_installed
from nx_engine.modules.catalogue.records import (
    AffectedLine,
    Confirmation,
    Permit,
    Rule,
    RuleChange,
    RuleEffect,
    RuleField,
    Scope,
    ScopeKind,
    Use,
)
from nx_engine.modules.catalogue.retests.plan import Neighbours
from nx_engine.modules.catalogue.retests.service import Retests
from nx_engine.modules.catalogue.store import OpenSession
from nx_engine.modules.catalogue.updates.clock import Clock
from nx_engine.modules.catalogue.updates.reach import Reach
from nx_engine.modules.catalogue.updates.records import Change
from nx_engine.modules.catalogue.updates.signed import (
    DEVELOPMENT_KEY,
    TrustedKeys,
    development_key,
    public_part,
    trusted_keys,
)
from nx_engine.modules.catalogue.updates.terms import put
from nx_engine.modules.catalogue.updates.watch import TermsWatch
from nx_engine.modules.catalogue.weights.loads import Jobs, Load
from nx_engine.modules.catalogue.weights.service import ModelFiles, NotAllowedError

MAX_CHAIN = 20
"""A model built on more steps than this is refused, so that a loop cannot hang the gate."""


class RuleError(CatalogueError):
    code = "catalogue.rule_not_valid"
    status = 422
    next_step = "Correct the rule, then save it again."


class RuleNotFoundError(CatalogueError):
    code = "catalogue.rule_not_found"
    status = 404
    next_step = "Go back to the list of rules and choose one that is there."


class ConditionNotFoundError(CatalogueError):
    code = "catalogue.condition_not_found"
    status = 404
    next_step = "Open the model again and read the conditions of its licence."


RETEST_SECONDS = 20.0
"""So often the app looks how far the tests of new base models are (proposed)."""

_clocks: list[Clock] = []


def create() -> Catalogue:
    """Return the implementation of this module's contract. The registry calls this once."""
    return CatalogueService(
        security=registry.get(Security),
        projects=registry.get(Projects),
        versions=registry.get(Registry),
        documents=ArtifactDocuments(),
    )


def start() -> None:
    """The engine calls this when the workspace is open."""
    service = registry.get(Catalogue)
    if isinstance(service, CatalogueService):
        service.files.shelf.clean_up()
        service.updates.open()
        registry.get(Projects).register(service.retests)
        lists = Clock(service.updates.look_if_due, name="catalogue-lists")
        tests = Clock(
            service.retests.tick, name="catalogue-retests", first=5.0, every=RETEST_SECONDS
        )
        service.retests.wake = tests.wake
        _clocks.extend((lists, tests))
        for clock in _clocks:
            clock.start()


def stop() -> None:
    """Called before the workspace closes."""
    while _clocks:
        _clocks.pop().close()
    service = registry.get(Catalogue)
    if isinstance(service, CatalogueService):
        service.files.loads.close()


def _if_real[C](module: str, contract: type[C]) -> C | None:
    """Another module, unless it is off or played by a stand-in: made-up data is not affected by
    anything. These modules use this one themselves, so they are asked for only when they are
    needed, and are not in `module.toml`."""
    active = registry.current()
    return active.get(contract) if active.source(module) == "real" else None


def _neighbours() -> Neighbours:
    """Asked for lazily, for the same reason."""
    return Neighbours(
        registry=lambda: registry.get(Registry),
        evaluation=lambda: registry.get(Evaluation),
        training=lambda: registry.get(Training),
        datasets=lambda: registry.get(Datasets),
        compute=lambda: registry.get(Compute),
        cost=lambda: registry.get(Cost),
        fit=lambda: registry.get(Fit),
    )


def keys_of_this_app() -> TrustedKeys:
    """The keys of the release. On the computer of a developer also one that was made there."""
    keys = dict(trusted_keys())
    place = host.packs_dir().with_name("catalogue-development.key")
    if registry.current().source("") == "fake" and place.is_file():
        keys[DEVELOPMENT_KEY] = public_part(development_key(place))
    return keys


def models_dir() -> Path:
    """The folder for models, which all workspaces of this computer share, like the packs."""
    return host.packs_dir().with_name("models")


class CatalogueService:
    """Implements `nx_engine.contracts.catalogue.Catalogue`, and what its own screens need."""

    def __init__(
        self,
        *,
        session: OpenSession = db.session,
        read_session: OpenSession = db.read_session,
        security: Security,
        projects: Projects,
        documents: DocumentStore,
        versions: Registry | None = None,
        installed: InstalledCatalogue | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        folder: Callable[[], Path] = models_dir,
        workspace_id: Callable[[], str] = lambda: host.workspace().id,
        file_lists: Mapping[str, Mapping[str, Any]] | None = None,
        get_compute: Callable[[], Compute] = lambda: registry.get(Compute),
        load_jobs: Jobs = cast(Jobs, jobs),  # noqa: B008 - the module itself
        datasets: Callable[[], Datasets | None] = lambda: _if_real("datasets", Datasets),
        routes: Callable[[], Router | None] = lambda: _if_real("router", Router),
        keys: Callable[[], TrustedKeys] = keys_of_this_app,
        publish: Callable[[str, Mapping[str, object]], None] = events.publish,
        neighbours: Neighbours | None = None,
    ) -> None:
        self.installed = installed or load_installed()
        """The models of the app, with the terms of the newest list that this workspace took."""

        self._store = store.CatalogueStore(session, read_session)
        self._audit = security.audit
        self._projects = projects
        self._versions = versions
        self._clock = clock
        self._get_compute = get_compute
        self.approvals = Approvals(
            tables=self._store,
            audit=security.audit,
            projects=projects,
            documents=documents,
            get_model=self.get_model,
            clock=clock,
        )
        self.files = ModelFiles(
            session=session,
            read_session=read_session,
            security=security,
            clock=clock,
            folder=folder,
            workspace_id=workspace_id,
            judge=self.judge_new,
            lists=file_lists,
            jobs=load_jobs,
        )
        self._seen_uses: set[tuple[str, str, Purpose, date]] = set()
        self.updates = TermsWatch(
            installed=self.installed,
            use=self._use_list,
            reach=Reach(
                uses=self._store.uses,
                chain=self._chain,
                ask=self._ask_about,
                projects=projects,
                versions=lambda: self._versions,
                datasets=datasets,
                routes=routes,
            ),
            ask=self._ask_about,
            session=session,
            read_session=read_session,
            security=security,
            keys=keys,
            publish=publish,
            clock=clock,
        )

        self.retests = Retests(
            models=self,
            others=neighbours or _neighbours(),
            session=session,
            read_session=read_session,
            security=security,
            projects=projects,
            publish=publish,
            clock=clock,
            as_the_app=lambda: jobs.as_caller(None),
        )

    def _use_list(self, found: InstalledCatalogue) -> None:
        self.installed = found

    def _ask_about(
        self, entry: ModelEntry, purpose: Purpose, project_id: str | None, line_id: str | None
    ) -> LicenceDecision:
        """The gate for one model of the list, with the terms that the entry names."""
        return decide([entry], purpose, self._situation(project_id, line_id))

    # --- the contract ------------------------------------------------------

    def get_model(self, model_id: str) -> ModelEntry:
        entry = self._find(model_id)
        if entry is None:
            raise UnknownModelError(model_id)
        return entry

    def list_models(self, *, project_id: str | None = None) -> Sequence[ModelEntry]:
        """Without a project, only the rules of the whole workspace count here."""
        return [entry for entry, reason in self.all_models(project_id=project_id) if reason is None]

    def all_models(self, *, project_id: str | None = None) -> list[tuple[ModelEntry, str | None]]:
        """Every entry, with the reason when a rule blocks it here."""
        rules = self.rules()
        if project_id is None:
            rules = [rule for rule in rules if rule.scope.kind is ScopeKind.WORKSPACE]
        situation = self._situation(project_id, None, rules=rules)
        found: list[tuple[ModelEntry, str | None]] = []
        for entry in sorted(self._entries(), key=lambda entry: entry.id):
            decision = decide([entry], Purpose.JUDGE_REPORTING, situation)
            blocked = decision.code is DecisionCode.BLOCKED_BY_RULE
            found.append((entry, decision.reason if blocked else None))
        return found

    def licence_check(
        self,
        model_id: str,
        purpose: Purpose,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
        job_id: str | None = None,
        route_id: str | None = None,
        only_look: bool = False,
    ) -> LicenceDecision:
        purpose = Purpose(purpose)
        if only_look:
            return self.preview_check(model_id, purpose, project_id=project_id, line_id=line_id)
        project_id = self._project_of(project_id, line_id)
        entry = self._find(model_id)
        model = entry.id if entry else model_id
        permit = self._store.permit(job_id, model, purpose) if job_id is not None else None
        decision = self._check(model, purpose, project_id, line_id, permit)
        if not decision.allowed and purpose not in SHAPES_TRAINING_DATA:
            is_route = project_id is None and line_id is None and job_id is None
            decision = self._go_on(
                decision, project_id, line_id, permit, is_route=is_route, route_id=route_id
            )
        if decision.allowed:
            self._remember(model, purpose, project_id, line_id, None if permit else job_id)
        return decision

    def preview_check(
        self,
        model_id: str,
        purpose: Purpose,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
    ) -> LicenceDecision:
        """The same answer for a screen. Nothing is used yet, so nothing is noted."""
        return self._check(model_id, purpose, self._project_of(project_id, line_id), line_id, None)

    def _check(
        self,
        model_id: str,
        purpose: Purpose,
        project_id: str | None,
        line_id: str | None,
        permit: Permit | None,
    ) -> LicenceDecision:
        chain = self._chain(model_id)
        if chain is None:
            return self._refuse_unknown(model_id, purpose)
        situation = self._situation(project_id, line_id)
        return self._decide(chain, purpose, replace(situation, has_permit=permit is not None))

    def _go_on(
        self,
        refusal: LicenceDecision,
        project_id: str | None,
        line_id: str | None,
        permit: Permit | None,
        *,
        is_route: bool,
        route_id: str | None,
    ) -> LicenceDecision:
        """A newer list never stops what was there before it. So a version of our own keeps the
        terms that its base model had when the version was made, a job those that it started
        with, and a route those from before the change that found it. Only `router` asks without
        a project, a line and a job.

        This is for answering only. Whoever trains on answers gets the terms of today.
        """
        chain = self._chain(refusal.model_id)
        if chain is None:
            return refusal
        moments = [self._made_at(chain[0].id), permit.given_at if permit else None]
        since = min((one for one in moments if one is not None), default=None)
        older: list[ModelEntry] = []
        found: Change | None = None
        for entry in chain:
            base = self._base_of(entry.id) or entry
            change = self.updates.kept_since(base.id, since) if since else None
            if change is None and is_route:
                change = self.updates.kept_for_route(base.id, route_id)
            older.append(entry if change is None else put(entry, change.before))
            found = found or change
        if found is None:
            return refusal
        situation = replace(self._situation(project_id, line_id), has_permit=permit is not None)
        newer = [r for r in situation.rules if r.created_at and r.created_at > found.found_at]
        blocked = self._decide(chain, refusal.purpose, replace(situation, rules=newer))
        if blocked.code is DecisionCode.BLOCKED_BY_RULE:
            return refusal
        before = self._decide(older, refusal.purpose, situation)
        if not before.allowed:
            return refusal
        warning = (
            f"The terms changed on {found.found_at.date().isoformat()}, and a new use would be "
            f"refused: {refusal.reason} This was there before, so it goes on. Decide about it in "
            "the catalogue under “Changes”."
        )
        return replace(before, warnings=(*before.warnings, warning))

    def _made_at(self, version_id: str) -> datetime | None:
        """When a version of our own came into this workspace. None for every other model."""
        if self._versions is None:
            return None
        try:
            return self._versions.get(version_id).registered_at
        except RegistryError:
            return None

    def licence_chain(self, model_id: str) -> tuple[LicenceStep, ...]:
        chain = self._chain(model_id)
        if chain is None:
            raise UnknownModelError(model_id)
        return tuple(
            LicenceStep(
                model_id=entry.id,
                model_name=entry.name,
                weights_licence=entry.weights_licence,
                code_licence=entry.code_licence,
            )
            for entry in chain
        )

    def runs_here(self, model_id: str) -> RunsHereAnswer:
        return search.runs_here(self.get_model(model_id), self._get_compute())

    def default_teacher(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> ModelEntry | None:
        project_id = self._project_of(project_id, line_id)
        situation = self._situation(project_id, line_id)
        named = [self.installed.entries[key] for key in self.installed.default_teachers]
        for entry in named:
            if decide([entry], Purpose.TEACHER, situation).allowed:
                return entry
        return None

    # --- rules -------------------------------------------------------------

    def rules(self) -> list[Rule]:
        """The rules that count now: those that came with the app first, then the user's."""
        lifted = self._store.lifted_defaults()
        defaults = [rule for rule in self.installed.default_rules if rule.id not in lifted]
        return [*defaults, *self._store.rules()]

    def lifted_defaults(self) -> list[Rule]:
        lifted = self._store.lifted_defaults()
        return [rule for rule in self.installed.default_rules if rule.id in lifted]

    def draft_rule(
        self, effect: RuleEffect, field: RuleField, value: str, reason: str, scope: Scope
    ) -> Rule:
        value, reason = value.strip(), reason.strip()
        if not value:
            raise RuleError("The rule does not say what it is about.")
        if not reason:
            raise RuleError(
                "The rule has no reason.", next_step="Write one sentence that says why."
            )
        if len(reason) > 300 or "\n" in reason:
            raise RuleError("The reason is longer than one line of 300 characters.")
        if scope.kind is ScopeKind.LINE:
            raise RuleError("A rule covers the workspace, a business unit or a project.")
        if scope.kind is ScopeKind.PROJECT:
            self._projects.get(scope.id or "")
        if field is RuleField.MODEL:
            entry = self._find(value)
            if entry is None:
                raise UnknownModelError(value)
            value = entry.id
        return Rule(
            id=new_id(),
            effect=effect,
            field=field,
            value=value,
            reason=reason,
            scope=scope,
            created_at=self._clock(),
            created_by=LOCAL_USER.name,
        )

    def preview_rule(self, rule: Rule) -> RuleChange:
        """What would change, without changing anything."""
        return RuleChange(rule=rule, affected=self._affected([*self.rules(), rule]))

    def add_rule(self, rule: Rule) -> RuleChange:
        change = self.preview_rule(rule)
        with self._store.begin() as session:
            self._log_rule("catalogue.rule_added", change, session)
            store.add_rule(session, rule)
        return change

    def remove_rule(self, rule_id: str) -> RuleChange:
        """Remove a rule of the user, or lift one that came with the app."""
        rule = next((rule for rule in self.rules() if rule.id == rule_id), None)
        if rule is None:
            raise RuleNotFoundError("This rule is not there any more.")
        others = [other for other in self.rules() if other.id != rule_id]
        change = RuleChange(rule=rule, affected=self._affected(others))
        with self._store.begin() as session:
            self._log_rule("catalogue.rule_removed", change, session)
            if rule.built_in:
                store.lift_default(session, rule_id, self._clock())
            else:
                store.remove_rule(session, rule_id)
        return change

    def restore_default(self, rule_id: str) -> RuleChange:
        rule = next((rule for rule in self.lifted_defaults() if rule.id == rule_id), None)
        if rule is None:
            raise RuleNotFoundError("This rule is not among the ones that were lifted.")
        change = self.preview_rule(rule)
        with self._store.begin() as session:
            self._log_rule("catalogue.rule_restored", change, session)
            store.restore_default(session, rule_id)
        return change

    def _log_rule(self, action: str, change: RuleChange, session: object) -> None:
        rule = change.rule
        lines = sorted({line.line_id for line in change.affected})
        self._audit.record(
            action,
            "catalogue_rule",
            rule.id,
            {
                "effect": rule.effect.value,
                "field": rule.field.value,
                "value": rule.value[:300],
                "reason": rule.reason,
                "scope": rule.scope.kind.value,
                "scope_id": rule.scope.id,
                "affected_line_count": len(lines),
                "affected_line_ids": ",".join(lines[:8]),
            },
            category=AuditCategory.POLICY_CHANGE,
            project_id=rule.scope.id if rule.scope.kind is ScopeKind.PROJECT else None,
            session=session,
        )

    def _affected(self, new_rules: Sequence[Rule]) -> tuple[AffectedLine, ...]:
        """The model lines for which another set of rules gives another answer."""
        affected: list[AffectedLine] = []
        for use in self._store.uses():
            chain = self._chain(use.model_id)
            if chain is None:
                continue
            now = self._situation(use.project_id, use.line_id)
            before = self._decide(chain, use.purpose, now)
            after = self._decide(chain, use.purpose, replace(now, rules=new_rules))
            if before.allowed != after.allowed:
                affected.append(
                    AffectedLine(
                        line_id=use.line_id,
                        line_name=self._line_name(use.line_id),
                        model_id=use.model_id,
                        purpose=use.purpose,
                        before=before.code,
                        after=after.code,
                    )
                )
        return tuple(sorted(affected, key=lambda line: (line.line_name, line.model_id)))

    # --- conditions --------------------------------------------------------

    def confirm_condition(self, model_id: str, condition_id: str) -> Confirmation:
        """The user says that a condition of the licence is met, for its present version."""
        entry = self.get_model(model_id)
        licences = [entry.weights_licence, entry.code_licence, *entry.further_terms]
        for licence in filter(None, licences):
            if any(condition.id == condition_id for condition in licence.conditions):
                break
        else:
            raise ConditionNotFoundError(f"The licence of {entry.name} has no such condition.")
        confirmation = Confirmation(
            model_id=entry.id,
            condition_id=condition_id,
            licence_version=licence.version,
            confirmed_by=LOCAL_USER.name,
            confirmed_at=self._clock(),
        )
        with self._store.begin() as session:
            self._audit.record(
                "catalogue.condition_confirmed",
                "model",
                entry.id,
                {
                    "condition_id": condition_id,
                    "licence": licence.name,
                    "licence_version": licence.version,
                },
                category=AuditCategory.APPROVAL,
                session=session,
            )
            store.add_confirmation(session, confirmation)
        return confirmation

    # --- files -------------------------------------------------------------

    def local_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        return self.files.local(self.get_model(model_id), to_train=to_train)

    def check_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        return self.files.check(self.get_model(model_id), to_train=to_train)

    def fetch(
        self,
        model_id: str,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
        job_id: str | None = None,
        to_train: bool = False,
        on_progress: Callable[[int, int], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> LocalModel:
        decision = self.licence_check(
            model_id, Purpose.BASE, project_id=project_id, line_id=line_id, job_id=job_id
        )
        if not decision.allowed:
            raise NotAllowedError(decision.reason, next_step=decision.next_step)
        return self.files.fetch(
            self.get_model(model_id),
            to_train=to_train,
            on_progress=on_progress,
            is_cancelled=is_cancelled,
        )

    def check_download(self, model_id: str) -> None:
        """Raise what `start_download` would raise. Fine when the files are here."""
        self.files.check_download(self.get_model(model_id))

    def start_download(self, model_id: str) -> Load:
        """In the background, where the screens show it."""
        return self.files.download(self.get_model(model_id))

    def download(self, load_id: str) -> Load:
        return self.files.loads.get(load_id)

    def cancel_download(self, load_id: str) -> Load:
        return self.files.loads.cancel(load_id)

    def fetch_estimate(self, model_id: str) -> FetchEstimate:
        return self.files.estimate(self.get_model(model_id))

    def judge_new(self, entry: ModelEntry) -> LicenceDecision:
        """The gate for a model that somebody wants to import. The rules of the workspace count.
        Those of a project count when the project uses the model."""
        rules = [rule for rule in self.rules() if rule.scope.kind is ScopeKind.WORKSPACE]
        return decide([entry], Purpose.BASE, self._situation(None, None, rules=rules))

    def find(self, name: str) -> ModelEntry | None:
        """A model by its ID, another name or its repository. None when nobody knows it."""
        return self._find(name)

    def lines_that_used(self, model_id: str) -> int:
        return len({use.line_id for use in self._store.uses() if use.model_id == model_id})

    # --- helpers -----------------------------------------------------------

    def _entries(self) -> list[ModelEntry]:
        return [*self.installed.entries.values(), *self.files.imported()]

    def _find(self, name: str) -> ModelEntry | None:
        model_id = self.installed.resolve(name)
        if model_id is not None:
            return self.installed.entries[model_id]
        wanted = name.strip().casefold()
        for entry in self.files.imported():
            if wanted in (entry.id, (entry.repository or "").casefold()):
                return entry
        return self._tuned(name)

    def _tuned(self, version_id: str) -> ModelEntry | None:
        """A version of our own registry, seen as a model that is built on another one."""
        if self._versions is None:
            return None
        try:
            version = self._versions.get(version_id)
        except RegistryError:
            return None
        parent_id = version.parent_version_id or version.base.model_id
        base = self._base_of(version_id)
        if base is None:
            return None
        restricted = [
            teacher.name
            for teacher in version.teachers
            if (entry := self._find(teacher.model_id)) is None
            or terms_of(entry)[:1] == ()
            or terms_of(entry)[0].licence_class is not LicenceClass.PERMISSIVE
        ]
        return replace(
            base,
            id=version.id,
            name=f"{self._line_name(version.line_id)} {version.name}",
            kind=ModelKind.TUNED,
            use=ModelUse.CHAT,
            base_model_id=parent_id,
            repository=None,
            revision=None,
            aliases=(),
            trained_on_restricted_output=(
                Fact(value=True, note=f"Its teachers or judges: {', '.join(sorted(restricted))}.")
                if restricted
                else base.trained_on_restricted_output
            ),
        )

    def _chain(self, model_id: str) -> list[ModelEntry] | None:
        """The model and everything it is built on. None when one step is unknown."""
        chain: list[ModelEntry] = []
        next_id: str | None = model_id
        while next_id is not None:
            entry = self._find(next_id)
            if entry is None or len(chain) == MAX_CHAIN:
                return None
            chain.append(entry)
            next_id = entry.base_model_id
        return chain

    def _decide(
        self, chain: Sequence[ModelEntry], purpose: Purpose, situation: Situation
    ) -> LicenceDecision:
        bases = {entry.id: base.id for entry in chain if (base := self._base_of(entry.id))}
        decision = decide(chain, purpose, replace(situation, terms_from=bases))
        if decision.allowed and purpose in SHAPES_TRAINING_DATA:
            return self._with_its_data(decision, chain, purpose, situation)
        return decision

    def _with_its_data(
        self,
        decision: LicenceDecision,
        chain: Sequence[ModelEntry],
        purpose: Purpose,
        situation: Situation,
    ) -> LicenceDecision:
        """What a version of our own learned from other models goes on to its students, so each of
        those models needs the permission too, and an approval of one of them counts here."""
        for entry in chain:
            for teacher in self._teachers_of(entry):
                its = self._chain(teacher.model_id)
                found = (
                    self._refuse_unknown(teacher.model_id, purpose)
                    if its is None
                    else self._decide(its, purpose, situation)
                )
                if not found.allowed:
                    return replace(
                        found,
                        model_id=chain[0].id,
                        reason=f"{entry.name} learned from {teacher.name}, and what it learned goes "
                        f"on to its students. {found.reason}",
                    )
                if decision.approval_id is None and found.approval_id is not None:
                    decision = replace(
                        decision,
                        approval_id=found.approval_id,
                        approved_by=found.approved_by,
                        approval_ends_on=found.approval_ends_on,
                    )
        return decision

    def _teachers_of(self, entry: ModelEntry) -> Sequence[TeacherRef]:
        if self._versions is None or entry.kind is not ModelKind.TUNED:
            return ()
        return self._versions.get(entry.id).teachers

    def _base_of(self, version_id: str) -> ModelEntry | None:
        """The base model of a version of our own. None for every other model."""
        if self._versions is None:
            return None
        try:
            return self._find(self._versions.get(version_id).base.model_id)
        except RegistryError:
            return None

    def _refuse_unknown(self, name: str, purpose: Purpose) -> LicenceDecision:
        family = self.installed.family_of(name)
        hint = (
            f"The name looks like a {family.name} model. {family.terms.summary}" if family else ""
        )
        decision = refuse_unknown(name, purpose, self._clock(), hint)
        if family is None:
            return decision
        return replace(decision, terms_name=family.terms.name, terms_url=family.terms.url)

    def _situation(
        self, project_id: str | None, line_id: str | None, *, rules: Sequence[Rule] | None = None
    ) -> Situation:
        rules = self.rules() if rules is None else rules
        unit = None
        if project_id is not None:
            try:
                unit = self._projects.get(project_id).business_unit
            except ProjectsError:
                unit = None
        return Situation(
            now=self._clock(),
            rules=rules,
            confirmations=self._store.confirmations(),
            approvals=self._store.approvals(),
            project_id=project_id,
            business_unit=unit,
            line_id=line_id,
            names=self._project_names(rules),
        )

    def _project_names(self, rules: Iterable[Rule]) -> dict[str, str]:
        names: dict[str, str] = {}
        for rule in rules:
            if rule.scope.kind is ScopeKind.PROJECT and rule.scope.id is not None:
                try:
                    names[rule.scope.id] = self._projects.get(rule.scope.id).name
                except ProjectsError:
                    continue
        return names

    def _project_of(self, project_id: str | None, line_id: str | None) -> str | None:
        if project_id is not None or line_id is None:
            return project_id
        try:
            return self._projects.get_line(line_id).project_id
        except ProjectsError:
            return None

    def _line_name(self, line_id: str) -> str:
        try:
            return self._projects.get_line(line_id).name
        except ProjectsError:
            return line_id

    def _remember(
        self,
        model_id: str,
        purpose: Purpose,
        project_id: str | None,
        line_id: str | None,
        job_id: str | None,
    ) -> None:
        """Note who uses what. A line is written once a day, not for each call."""
        now = self._clock()
        key = (line_id or "", model_id, purpose, now.date())
        new_use = line_id is not None and key not in self._seen_uses
        if not new_use and job_id is None:
            return
        with self._store.begin() as session:
            if job_id is not None:
                store.add_permit(
                    session, Permit(job_id=job_id, model_id=model_id, purpose=purpose, given_at=now)
                )
            if new_use and line_id is not None:
                store.record_use(
                    session,
                    Use(
                        line_id=line_id,
                        project_id=project_id,
                        model_id=model_id,
                        purpose=purpose,
                        last_used_at=now,
                    ),
                )
        self._seen_uses.add(key)

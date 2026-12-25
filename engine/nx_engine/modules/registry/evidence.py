"""What an evidence pack says: why a version was released, by whom, and what is not known
(REG-6, DAT-9).

Every part is collected on its own. A part that cannot be read is named in ``missing`` with
its reason, and never left out quietly. The pack holds only totals and IDs of test cases,
documents and rows, no text of them.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import select

from nx_engine import __version__
from nx_engine.contracts.catalogue import Catalogue, CatalogueError, LicenceStep
from nx_engine.contracts.cost import Cost, CostFilter, GroupBy, TotalRow
from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.distill import Distill, DistillError, DistilOverride
from nx_engine.contracts.evaluation import (
    Evaluation,
    EvaluationError,
    EvaluationRun,
    GateResult,
    Performance,
    RuleStatus,
)
from nx_engine.contracts.fit import Fit, FitVerdict, Override
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import (
    Direction,
    GateChange,
    GateDecision,
    GateEvidence,
    GateProblem,
    GateRequest,
    GateSetting,
    Method,
    NodeKind,
    RegistryError,
    TraceGap,
    Version,
    VersionOrigin,
    VersionStatus,
    trained_version,
)
from nx_engine.core.errors import AppError
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.core.types import ContractModel
from nx_engine.modules.registry.approvers import in_words
from nx_engine.modules.registry.cards import CardTexts
from nx_engine.modules.registry.lineage import Lineage
from nx_engine.modules.registry.models import VersionRow
from nx_engine.modules.registry.ports import OpenSession

_log = logging.getLogger(__name__)

KNOWN_ERRORS = (
    AppError,
    CatalogueError,
    DatasetsError,
    DistillError,
    EvaluationError,
    ProjectsError,
    RegistryError,
)
"""Each of them has a plain sentence in ``detail``."""
CLOCK = (
    "All times come from the clock of the computer that made this pack. Nobody else confirmed them."
)
_MAX_GAPS = 20


class Missing(ContractModel):
    """A part of the evidence that is not in the pack, and why."""

    part: str
    reason: str


class Risk(ContractModel):
    title: str
    detail: str


class SubjectFile(ContractModel):
    name: str
    sha256: str
    size_bytes: int


class Subject(ContractModel):
    """The version that this pack is about."""

    id: str
    number: int
    name: str
    line_id: str
    line_name: str
    project_id: str
    project_name: str
    digest: str
    """Of the record of the version: its base model, method, datasets and files."""
    origin: VersionOrigin
    owner_name: str
    method: str
    registered_at: datetime
    trained_at: datetime | None
    files: list[SubjectFile]


class BuilderPart(ContractModel):
    name: str
    did: list[str]
    """For example "trained it". From the activity log."""


class ApprovalPart(ContractModel):
    name: str
    at: datetime
    reason: str
    named_by: str = ""
    """Who let this person stand in while an approver was away. Empty for an approver."""


class DecisionPart(ContractModel):
    id: str
    statement: str
    """Who asked and who decided, in one plain sentence."""
    same_person: bool
    requested_by: str
    decided_by: str
    decided_at: datetime
    reason: str
    gate_was_off: bool
    by_rule: bool = False
    """``decided_by`` had allowed the release beforehand, and nobody looked at this version."""
    override_by: str | None
    override_ends_at: datetime | None
    problems: list[GateProblem]
    """What stood against the release. Not empty only with an override."""
    built_by: tuple[BuilderPart, ...] = ()
    """Everybody who trained the version, or changed its dataset or its tests. Packs from before
    the app kept this say nothing here."""
    approved_by: tuple[ApprovalPart, ...] = ()


class SeenPart(ContractModel):
    """The page that the person saw when deciding, word for word."""

    digest: str
    changes: list[GateChange]
    evidence: list[GateEvidence]


class TestsPart(ContractModel):
    gate: GateResult
    run: EvaluationRun | None


class Spent(ContractModel):
    activity: str
    amounts: list[str]
    """One for each currency, for example ``12.50 USD``."""
    entries: int
    open_entries: int
    """Their price is not known, so the real sum is higher."""


class CostPart(ContractModel):
    """What answers cost, against the live version, and what was spent on this model line."""

    this_version: str | None
    """For 1,000 test cases, measured in the test run."""
    live_version_name: str | None
    live_version: str | None
    change_percent: float | None
    """Below zero when this version is cheaper than the live one."""
    explanation: str
    spent: list[Spent]


class FitPart(ContractModel):
    verdict: FitVerdict
    overrides: list[Override]
    """Everybody who ever overruled a "no" on this model line, the newest first. One that ended
    before the release still explains why this version was tuned."""


class DistillationPart(ContractModel):
    overrides: list[DistilOverride]
    """Everybody who ever overruled the test of a teacher and a student on this model line, the
    newest first."""


class LicencePart(ContractModel):
    applies_to: str
    name: str
    version: str
    url: str
    read_on: str
    conditions: list[str]


class DatasetPart(ContractModel):
    version_id: str
    name: str
    role: str
    digest: str
    row_count: int
    accepted_overlaps: list[str]
    """Why a person kept an overlap between training data and test data."""
    made_up_test_rows: int = 0
    """Made-up rows on the test side. A score on them says less about real documents."""
    made_up_test_reason: str | None = None
    """Why a person allowed them there."""


class LineageCount(ContractModel):
    kind: NodeKind
    count: int


class LineagePart(ContractModel):
    """Totals only. The whole trace is on the page of the version in the app."""

    counts: list[LineageCount]
    gaps: list[TraceGap]
    gap_count: int


class BasePart(ContractModel):
    model_id: str
    name: str
    revision: str
    digest: str
    licence: str


class TeacherPart(ContractModel):
    model_id: str
    name: str
    terms_version: str | None
    from_dataset: str | None = None
    """The dataset whose rows it wrote. None when the training run names it itself."""


class ChartPart(ContractModel):
    """A chart that a person attached, with the numbers behind it."""

    chart_id: str
    title: str
    finding: str
    png_base64: str
    table_csv: str
    attached_by: str
    attached_at: datetime


class EvidencePack(ContractModel):
    """The content of ``evidence.json``."""

    format: Literal["nx.evidence/v1"]
    id: str
    made_at: datetime
    made_with: str
    clock: str
    sample_data: bool
    """True when a part of the evidence is made up."""
    subject: Subject
    card: CardTexts
    """What a person wrote on the model card before this release."""
    decision: DecisionPart
    seen: SeenPart
    tests: TestsPart | None
    cost: CostPart | None
    fit: FitPart | None
    distillation: DistillationPart | None = None
    risks: list[Risk]
    base: BasePart
    teachers: list[TeacherPart]
    datasets: list[DatasetPart]
    lineage: LineagePart | None
    licences: list[LicencePart]
    gates: list[GateSetting]
    charts: list[ChartPart]
    missing: list[Missing]


@dataclass(slots=True, kw_only=True)
class Facts:
    """Everything but the decision. It is collected before the decision is stored."""

    subject: Subject
    base: BasePart
    teachers: list[TeacherPart]
    gates: list[GateSetting]
    card: CardTexts = field(default_factory=CardTexts)
    tests: TestsPart | None = None
    cost: CostPart | None = None
    fit: FitPart | None = None
    distillation: DistillationPart | None = None
    datasets: list[DatasetPart] = field(default_factory=list)
    lineage: LineagePart | None = None
    licences: list[LicencePart] = field(default_factory=list)
    charts: list[ChartPart] = field(default_factory=list)
    risks: list[Risk] = field(default_factory=list)
    missing: list[Missing] = field(default_factory=list)
    sample_data: bool = False

    def pack(self, pack_id: str, decision: GateDecision, made_at: datetime) -> EvidencePack:
        request = decision.request
        override = decision.override
        return EvidencePack(
            format="nx.evidence/v1",
            id=pack_id,
            made_at=made_at,
            made_with=f"Nx FineTuningApp {__version__}",
            clock=CLOCK,
            sample_data=self.sample_data,
            subject=self.subject,
            card=self.card,
            decision=DecisionPart(
                id=decision.id,
                statement=who_decided(decision, self.subject.owner_name),
                same_person=decision.same_person,
                requested_by=decision.requested_by.name,
                decided_by=decision.decided_by.name,
                decided_at=decision.decided_at,
                reason=decision.reason,
                gate_was_off=decision.is_automatic and not decision.by_rule,
                by_rule=decision.by_rule,
                override_by=None if override is None else override.approver_name,
                override_ends_at=None if override is None else override.ends_at,
                problems=list(request.problems),
                built_by=tuple(
                    BuilderPart(name=it.actor.name, did=list(it.did)) for it in decision.made_by
                ),
                approved_by=tuple(
                    ApprovalPart(name=it.by.name, at=it.at, reason=it.reason, named_by=it.named_by)
                    for it in decision.approvals
                ),
            ),
            seen=SeenPart(
                digest=request.digest,
                changes=list(request.changes),
                evidence=list(request.evidence),
            ),
            tests=self.tests,
            cost=self.cost,
            fit=self.fit,
            distillation=self.distillation,
            risks=[*_decision_risks(decision), *self.risks],
            base=self.base,
            teachers=self.teachers,
            datasets=self.datasets,
            lineage=self.lineage,
            licences=self.licences,
            gates=self.gates,
            charts=self.charts,
            missing=self.missing,
        )


def who_decided(decision: GateDecision, owner_name: str) -> str:
    built = " ".join(f"{it.actor.name} {in_words(it.did)}." for it in decision.made_by)
    if decision.by_rule:
        return (
            f"Nobody looked at this release before it happened. {decision.decided_by.name} had "
            "allowed the app to release a refreshed version of this model line by itself, once it "
            f"passed its tests. {built}".strip()
        )
    if decision.is_automatic:
        return (
            "Nobody decided about this release. The gate was off for this project, so the app "
            f"let the version pass after its tests. {built}".strip()
        )
    if decision.same_person:
        name = decision.decided_by.name
        if name == owner_name or decision.decided_by in [it.actor for it in decision.made_by]:
            return (
                f"The same person built and approved this version: {name}. "
                "No second person looked at it."
            )
        return (
            f"The same person asked for this release and approved it: {name}. No second person "
            f"looked at it. The owner of the version is {owner_name}."
        )
    return (
        f"{built} {decision.requested_by.name} asked for this release, and "
        f"{in_words([it.by.name for it in decision.approvals] or [decision.decided_by.name])} "
        "approved it."
    ).strip()


def _decision_risks(decision: GateDecision) -> Iterator[Risk]:
    if decision.is_automatic:
        yield Risk(title="No person decided", detail=decision.reason)
    elif decision.same_person:
        yield Risk(
            title="No second pair of eyes",
            detail="The person who asked for the release approved it.",
        )
    for problem in decision.request.problems:
        yield Risk(title="Released in spite of a problem", detail=problem.reason)


class Collector:
    """Asks the other modules. No session of this module is open meanwhile."""

    def __init__(
        self,
        *,
        read_session: OpenSession,
        load_version: Callable[[str], Version],
        lineage: Lineage,
        gate_settings: Callable[[str], tuple[GateSetting, ...]],
        projects: Projects,
        evaluation: Evaluation,
        datasets: Datasets,
        catalogue: Catalogue,
        cost: Cost,
        fit: Fit,
        distill: Distill,
    ) -> None:
        self._read = read_session
        self._load_version = load_version
        self._lineage = lineage
        self._gate_settings = gate_settings
        self._projects = projects
        self._evaluation = evaluation
        self._datasets = datasets
        self._catalogue = catalogue
        self._cost = cost
        self._fit = fit
        self._distill = distill

    def collect(self, request: GateRequest) -> Facts:
        version = self._load_version(request.subjects[0].id)
        facts = Facts(
            subject=self._subject(version, request.subjects[0].version),
            base=BasePart(
                model_id=version.base.model_id,
                name=version.base.name,
                revision=version.base.revision,
                digest=version.base.digest,
                licence=version.base.licence,
            ),
            teachers=[
                TeacherPart(model_id=it.model_id, name=it.name, terms_version=it.terms_version)
                for it in version.teachers
            ],
            gates=list(self._gate_settings(version.project_id)),
            sample_data=bool(version.settings.get("sample")),
        )
        for part, add in (
            ("Test results", self._add_tests),
            ("Cost", self._add_cost),
            ("Is tuning worth it", self._add_fit),
            ("Test of teacher and student", self._add_distillation),
            ("Datasets", self._add_datasets),
            ("Where it comes from", self._add_lineage),
            ("Licences", self._add_licences),
        ):
            try:
                add(facts, version)
            except KNOWN_ERRORS as error:
                facts.missing.append(Missing(part=part, reason=error.detail))
            except Exception:  # an error of another module does not stop a release
                _log.exception("The evidence “%s” of %s is missing", part, version.id)
                reason = "The app could not read it because of an error."
                facts.missing.append(Missing(part=part, reason=reason))
        made = trained_version(version, self._load_version)
        if made.origin is VersionOrigin.IMPORT:
            facts.risks.append(
                Risk(
                    title="Made outside this workspace",
                    detail="The app cannot confirm how this version was made. " + (made.note or ""),
                )
            )
        return facts

    def _subject(self, version: Version, digest: str) -> Subject:
        line = self._projects.get_line(version.line_id)
        project = self._projects.get(version.project_id)
        return Subject(
            id=version.id,
            number=version.number,
            name=version.name,
            line_id=line.id,
            line_name=line.name,
            project_id=project.id,
            project_name=project.name,
            digest=digest,
            origin=version.origin,
            owner_name=version.owner_name,
            method=version.method.value,
            registered_at=version.registered_at,
            trained_at=version.trained_at,
            files=[
                SubjectFile(name=it.name, sha256=it.digest, size_bytes=it.size_bytes)
                for it in version.files
            ],
        )

    # Tests

    def _add_tests(self, facts: Facts, version: Version) -> None:
        gate = self._evaluation.gate(version.id)
        run = None
        if gate.run_id is None:
            reason = f"There is no test run that counts for this release. {gate.summary}"
            facts.missing.append(Missing(part="Scores", reason=reason))
        else:
            try:
                run = self._evaluation.get_run(gate.run_id)
            except KNOWN_ERRORS as error:
                facts.missing.append(Missing(part="Scores", reason=error.detail))
        facts.tests = TestsPart(gate=gate, run=run)
        facts.risks += _test_risks(gate, run)

    # Cost

    def _add_cost(self, facts: Facts, version: Version) -> None:
        run = facts.tests.run if facts.tests else None
        mine = run.performance if run is not None else Performance()
        with self._read() as session:
            live = session.execute(
                select(VersionRow.id, VersionRow.number).where(
                    VersionRow.line_id == version.line_id,
                    VersionRow.status == VersionStatus.LIVE,
                    VersionRow.id != version.id,
                )
            ).first()
        other = Performance()
        if live is not None:
            other = self._performance(live.id)
        change, explanation = _cost_change(mine, other, None if live is None else live.number)
        totals = self._cost.totals(GroupBy.ACTIVITY, CostFilter(line_id=version.line_id))
        facts.sample_data = facts.sample_data or self._cost.is_sample_data
        facts.cost = CostPart(
            this_version=_money(mine),
            live_version_name=None if live is None else f"v{live.number}",
            live_version=_money(other),
            change_percent=change,
            explanation=explanation,
            spent=[_spent(row) for row in (*totals.rows, totals.total)] if totals.rows else [],
        )
        if facts.cost.this_version is None:
            facts.missing.append(
                Missing(
                    part="Cost of the answers",
                    reason="The test run did not measure what the answers of this version cost.",
                )
            )

    def _performance(self, version_id: str) -> Performance:
        try:
            gate = self._evaluation.gate(version_id)
            if gate.run_id is not None:
                return self._evaluation.get_run(gate.run_id).performance
        except KNOWN_ERRORS:
            pass
        return Performance()

    def _add_fit(self, facts: Facts, version: Version) -> None:
        verdict = self._fit.latest_verdict(version.line_id)
        if verdict is None:
            reason = "Nobody checked whether tuning is worth it for this model line."
            facts.missing.append(Missing(part="Is tuning worth it", reason=reason))
            return
        overrides = list(self._fit.overrides(version.line_id))
        facts.sample_data = facts.sample_data or self._fit.is_sample_data
        facts.fit = FitPart(verdict=verdict, overrides=overrides)
        if verdict.is_no:
            facts.risks.append(Risk(title="The fit check said no", detail=verdict.headline))
        facts.risks += [
            Risk(title="The fit check may be out of date", detail=change)
            for change in verdict.changed_since
        ]

    def _add_distillation(self, facts: Facts, version: Version) -> None:
        try:
            overrides = list(self._distill.overrides(version.line_id))
        except ModuleNotAvailableError:
            if version.method not in (Method.DISTIL_WRITTEN, Method.DISTIL_ON_POLICY):
                return
            raise
        if overrides:
            facts.distillation = DistillationPart(overrides=overrides)

    # What it was made from

    def _add_datasets(self, facts: Facts, version: Version) -> None:
        if not version.datasets:
            reason = "Nobody said what this version was trained on."
            facts.missing.append(Missing(part="Datasets", reason=reason))
        for ref in version.datasets:
            try:
                found = self._datasets.get_version(ref.dataset_version_id)
            except KNOWN_ERRORS as error:
                part = f"The dataset {ref.dataset_version_id}"
                facts.missing.append(Missing(part=part, reason=error.detail))
                continue
            name = f"{found.dataset_name}, version {found.number}"
            facts.sample_data = facts.sample_data or found.sample_data
            facts.datasets.append(
                DatasetPart(
                    version_id=found.id,
                    name=name,
                    role=ref.role.value,
                    digest=ref.digest,
                    row_count=found.row_count,
                    accepted_overlaps=list(found.accepted_overlaps),
                    made_up_test_rows=found.synthetic_in_test,
                    made_up_test_reason=found.synthetic_in_test_reason,
                )
            )
            facts.teachers += [
                TeacherPart(
                    model_id=it.model_id,
                    name=f"{it.model_id} ({it.provider})",
                    terms_version=it.terms_version,
                    from_dataset=name,
                )
                for it in found.teachers
                if all(it.model_id != known.model_id for known in facts.teachers)
            ]
            facts.risks += [
                Risk(title=f"{name} overlaps with test data", detail=reason)
                for reason in found.accepted_overlaps
            ]
            if found.synthetic_in_test:
                facts.risks.append(
                    Risk(
                        title=f"{name} has made-up rows in its test data",
                        detail=_made_up(found.synthetic_in_test, found.synthetic_in_test_reason),
                    )
                )

    def _add_lineage(self, facts: Facts, version: Version) -> None:
        trace = self._lineage.trace(
            version.id, Direction.BACKWARD, kind=NodeKind.VERSION, only=(), cursor=None, limit=1
        )
        facts.lineage = LineagePart(
            counts=[LineageCount(kind=it.kind, count=it.count) for it in trace.groups],
            gaps=list(trace.gaps[:_MAX_GAPS]),
            gap_count=len(trace.gaps),
        )
        broken = sum(gap.is_error for gap in trace.gaps)
        if broken:
            facts.risks.append(
                Risk(
                    title="The trace to the sources is not complete",
                    detail=f"{broken} {'link is' if broken == 1 else 'links are'} missing.",
                )
            )

    def _add_licences(self, facts: Facts, version: Version) -> None:
        for model_id, name in (
            (version.base.model_id, version.base.name),
            *((it.model_id, it.name) for it in facts.teachers),
        ):
            try:
                steps = self._catalogue.licence_chain(model_id)
            except KNOWN_ERRORS as error:
                part = f"The licence of {name}"
                facts.missing.append(Missing(part=part, reason=error.detail))
                continue
            facts.licences += _licences(steps)
        known = {licence.applies_to: licence for licence in facts.licences}
        facts.licences = list(known.values())


def _licences(steps: Iterable[LicenceStep]) -> Iterator[LicencePart]:
    for step in steps:
        for licence, what in (
            (step.weights_licence, "the weights"),
            (step.code_licence, "the code"),
        ):
            if licence is None:
                continue
            yield LicencePart(
                applies_to=f"{step.model_name}, {what}",
                name=licence.name,
                version=licence.version,
                url=licence.url,
                read_on=licence.read_on.isoformat(),
                conditions=[condition.text for condition in licence.conditions],
            )


def _test_risks(gate: GateResult, run: EvaluationRun | None) -> Iterator[Risk]:
    for rule in gate.rules:
        if rule.status in (RuleStatus.NOT_MEASURED, RuleStatus.NOT_ENOUGH_CASES):
            yield Risk(title=f"Not proven: {rule.title}", detail=rule.detail)
        elif rule.status is RuleStatus.WARNING:
            yield Risk(title=f"Warning: {rule.title}", detail=rule.detail)
    if run is None:
        return
    small = [part.name for part in run.slices if not part.enough_cases]
    if small:
        yield Risk(title="Too few test cases to be sure", detail=", ".join(small))
    warnings = [*run.warnings, *(run.score.warnings if run.score else ())]
    for warning in dict.fromkeys(warnings):
        yield Risk(title="Warning of the test run", detail=warning)
    if not run.included_blind:
        yield Risk(
            title="No blind test cases", detail="All test cases were visible during the work."
        )


def _made_up(rows: int, reason: str | None) -> str:
    return (
        f"Made-up rows: {rows:,}. A score on them says less about real documents. "
        f"The reason: {reason or 'nobody gave one'}"
    )


def _cost_change(
    mine: Performance, live: Performance, live_number: int | None
) -> tuple[float | None, str]:
    if live_number is None:
        return None, "No other version is live, so there is nothing to compare the cost with."
    now, before = mine.cost_per_1000_cases_micros, live.cost_per_1000_cases_micros
    if now is None or before is None:
        return None, f"The cost of this version or of v{live_number} was not measured."
    if mine.currency != live.currency:
        return None, "The two costs are in different currencies."
    if before == 0:
        return None, f"The answers of v{live_number} cost nothing, so there is no share."
    change = round((now - before) / before * 100, 1)
    if change == 0:
        return change, f"The answers cost the same as those of v{live_number}."
    word = "less" if change < 0 else "more"
    return change, f"The answers cost {abs(change):g}% {word} than those of v{live_number}."


def _money(performance: Performance) -> str | None:
    micros = performance.cost_per_1000_cases_micros
    if micros is None:
        return None
    return _amount(Decimal(micros) / 1_000_000, performance.currency or "")


def _amount(value: Decimal, currency: str) -> str:
    return f"{value:,.2f} {currency}".strip() if value >= 1 else f"{value:.4f} {currency}".strip()


def _spent(row: TotalRow) -> Spent:
    return Spent(
        activity=row.key or "",
        amounts=[_amount(Decimal(it.micros) / 1_000_000, it.currency) for it in row.amounts],
        entries=row.entries,
        open_entries=row.open_entries,
    )

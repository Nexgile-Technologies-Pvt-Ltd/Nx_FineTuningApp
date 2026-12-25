"""May this version be released? (EVL-7, EVL-8)

A decision rests on the policy, the test set in use, the newest run that counts, the runs about
safety and general skills, the labels of the judges and the live version. Their digest is stored with it. When
somebody asks and the digest is still the same, the stored decision is the answer, which is
quick. Otherwise the rules are applied again. So nobody has to remember to take a pass back.

Everything fails closed: an unknown version, a missing run and an error are all "not passed".
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter
from sqlalchemy import select

from nx_engine.contracts.evaluation import (
    GATE_CHANGED_TOPIC,
    Assessment,
    EarlierGate,
    GateResult,
    GateStatus,
    RuleResult,
    RuleStatus,
    RunState,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.registry import Registry, RegistryError, Version, VersionStatus
from nx_engine.contracts.security import THE_APP, Audit, AuditCategory
from nx_engine.core.ids import new_id
from nx_engine.modules.evaluation import rules
from nx_engine.modules.evaluation.answers import Answers
from nx_engine.modules.evaluation.cases import GraderConfig
from nx_engine.modules.evaluation.judges import JudgeReport, Judges
from nx_engine.modules.evaluation.models import GateRow, RunRow
from nx_engine.modules.evaluation.plan import PLAN, SideName
from nx_engine.modules.evaluation.policy import GeneralMode, Policies, ReleasePolicyVersion
from nx_engine.modules.evaluation.rules import Facts, GeneralFacts, LiveNow, SafetyFacts
from nx_engine.modules.evaluation.runs import Publish, Runs
from nx_engine.modules.evaluation.testsets import SessionFactory, TestSets

EARLIER = 20
"""How many older decisions come with a result."""
_RULES: TypeAdapter[tuple[RuleResult, ...]] = TypeAdapter(tuple[RuleResult, ...])
_WAS_LIVE = (VersionStatus.LIVE, VersionStatus.ROLLBACK_TARGET)
_PASSED_ONCE = (GateStatus.PASSED.value, GateStatus.OUT_OF_DATE.value)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Inputs:
    """What counts at one moment. It is read once, so a change in between cannot mix two."""

    version: Version
    policy: ReleasePolicyVersion
    test_set: TestSet | None
    run: RunRow | None
    safety_set: TestSet | None
    safety_run: RunRow | None
    general_set: TestSet | None
    general_run: RunRow | None
    live_id: str | None
    digest: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Deciding:
    """The test sets of a line that decide about a release, in the version that is in use."""

    quality: TestSet | None
    safety: TestSet | None
    general: TestSet | None


class Gates:
    def __init__(
        self,
        *,
        session: SessionFactory,
        read: SessionFactory,
        policies: Policies,
        test_sets: TestSets,
        runs: Runs,
        answers: Answers,
        judges: Judges,
        registry: Registry,
        audit: Audit,
        publish: Publish,
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read = read
        self._policies = policies
        self._test_sets = test_sets
        self._runs = runs
        self._answers = answers
        self._judges = judges
        self._registry = registry
        self._audit = audit
        self._publish = publish
        self._clock = clock

    # --- A version ---

    def gate(self, version_id: str) -> GateResult:
        try:
            version = self._registry.get(version_id)
        except RegistryError:
            return self._unknown(version_id)
        inputs = self._inputs(version)
        last = self._last(version_id)
        if last is None or last.inputs != inputs.digest:
            decided = self._decide(inputs, last)
            if inputs.run is None and last is None:
                # Nothing was ever tested, so there is nothing to keep.
                return self._result(decided, inputs.policy, ())
            last = self._store(decided)
        return self._result(last, inputs.policy, self._earlier(last))

    def refresh(self, line_id: str) -> None:
        """Look at every version of a line that has a run, and tell others what changed."""
        with self._read() as db:
            found = db.scalars(
                select(RunRow.version_id)
                .where(RunRow.line_id == line_id, RunRow.version_id.is_not(None))
                .distinct()
            ).all()
        for version_id in found:
            if version_id is not None:
                self.gate(version_id)

    def _unknown(self, version_id: str) -> GateResult:
        return GateResult(
            id=new_id(),
            version_id=version_id,
            line_id=None,
            status=GateStatus.NOT_MEASURED,
            summary="This version is not in the registry, so it cannot be released.",
            next_step="Choose a version from the list of the model line.",
            decided_at=self._clock(),
        )

    def _inputs(self, version: Version) -> _Inputs:
        policy = self._policies.current(version.line_id)
        sets = self.deciding(version.line_id, policy)
        test_set, safety_set, general_set = sets.quality, sets.safety, sets.general
        if policy.policy.general is GeneralMode.OFF:
            general_set = None
        run = self._counting_run(version.id, test_set, with_blind=policy.policy.blind)
        safety_run = self._counting_run(version.id, safety_set)
        general_run = self._counting_run(version.id, general_set)
        live = self._registry.live(version.line_id)
        live_id = live.id if live is not None else None
        was_live = version.status in _WAS_LIVE
        parts = [
            policy.number,
            _state(test_set),
            _state(safety_set),
            _result_digest(run),
            _result_digest(safety_run),
            *([] if general_set is None else [_state(general_set), _result_digest(general_run)]),
            "was live" if was_live else live_id,
            self._runs.line_settings(version.line_id).frontier_model_id,
            [
                self._judges.stamp(row.test_set_id, grader)
                for row in (run, safety_run, general_run)
                if row is not None
                for grader in self._judges_of(row)
            ],
        ]
        text = json.dumps(parts, sort_keys=True)
        return _Inputs(
            version=version,
            policy=policy,
            test_set=test_set,
            run=run,
            safety_set=safety_set,
            safety_run=safety_run,
            general_set=general_set,
            general_run=general_run,
            live_id=live_id,
            digest=hashlib.sha256(text.encode()).hexdigest(),
        )

    def deciding(self, line_id: str, policy: ReleasePolicyVersion) -> Deciding:
        sets = self._test_sets.for_line(line_id)
        quality = [one for one in sets if one.kind is TestSetKind.QUALITY]
        wanted = policy.policy.test_set_id
        chosen = next((one for one in quality if one.id == wanted), None)
        if wanted is None and quality:
            chosen = quality[0]
        return Deciding(
            quality=chosen,
            safety=next((one for one in sets if one.kind is TestSetKind.SAFETY), None),
            general=next((one for one in sets if one.kind is TestSetKind.GENERAL), None),
        )

    def _counting_run(
        self, version_id: str, test_set: TestSet | None, *, with_blind: bool = False
    ) -> RunRow | None:
        """The newest finished run with the test set version in use. A run with instructions of
        its own tested something else than the version."""
        if test_set is None:
            return None
        with self._read() as db:
            rows = db.scalars(
                select(RunRow)
                .where(
                    RunRow.version_id == version_id,
                    RunRow.test_set_id == test_set.id,
                    RunRow.test_set_version == test_set.version,
                    RunRow.state == RunState.SUCCEEDED.value,
                )
                .order_by(RunRow.id.desc())
            ).all()
        rows = [row for row in rows if row.subject.get("prompt") is None]
        if with_blind and test_set.blind_cases > 0:
            return next((row for row in rows if row.included_blind), rows[0] if rows else None)
        return rows[0] if rows else None

    def _decide(self, inputs: _Inputs, last: GateRow | None) -> GateRow:
        version, policy = inputs.version, inputs.policy
        passed_once = last is not None and last.status in _PASSED_ONCE
        results: list[RuleResult] = []
        if inputs.run is None:
            status, summary, next_step = self._nothing(inputs, passed_once)
        else:
            results = rules.check(policy.policy, self._facts(inputs.run, inputs=inputs))
            status, summary, next_step = _verdict(results, passed_once)
            if status is GateStatus.PASSED and last is not None:
                summary += _easier(last, policy)
        run, test_set = inputs.run, inputs.test_set
        return GateRow(
            id=new_id(),
            version_id=version.id,
            line_id=version.line_id,
            decided_at=self._clock(),
            inputs=inputs.digest,
            status=status.value,
            summary=summary,
            next_step=next_step,
            rules=_RULES.dump_python(tuple(results), mode="json"),
            run_id=run.id if run is not None else None,
            safety_run_id=inputs.safety_run.id if inputs.safety_run is not None else None,
            general_run_id=inputs.general_run.id if inputs.general_run is not None else None,
            test_set_id=test_set.id if test_set is not None else None,
            test_set_version=test_set.version if test_set is not None else None,
            policy_version=policy.number,
        )

    def _nothing(self, inputs: _Inputs, passed_once: bool) -> tuple[GateStatus, str, str]:
        test_set = inputs.test_set
        if test_set is None:
            return (
                GateStatus.NOT_MEASURED,
                "This model line has no test set that decides about a release.",
                "Make a test set, or choose one in the rules for a release.",
            )
        name = f"version {test_set.version} of “{test_set.name}”"
        next_step = f"Start a run with {name}" + (
            ", with the blind part." if inputs.policy.policy.blind and test_set.blind_cases else "."
        )
        if passed_once:
            return (
                GateStatus.OUT_OF_DATE,
                f"This version passed before. Since then the test set changed, and {name} "
                "decides now.",
                next_step,
            )
        return GateStatus.NOT_MEASURED, f"There is no finished run with {name}.", next_step

    # --- A run ---

    def assess(self, run_id: str) -> Assessment:
        """The rules for a run, for example of a model that nobody tuned."""
        row = self._runs.row(run_id)
        policy = self._policies.current(row.line_id)
        if row.state != RunState.SUCCEEDED.value:
            return self._no_assessment(row, policy, "This run has no result.")
        test_set = self._test_sets.get(row.test_set_id, row.test_set_version)
        if test_set.kind is not TestSetKind.QUALITY:
            about = "safety" if test_set.kind is TestSetKind.SAFETY else "general skills"
            return self._no_assessment(
                row, policy, f"This run was about {about}. It says nothing about right answers."
            )
        results = rules.check(policy.policy, self._facts(row))
        status, summary, _ = _verdict(results, False, who="It")  # often a model that nobody tuned
        deciding = self.deciding(row.line_id, policy).quality
        return Assessment(
            run_id=row.id,
            status=status,
            summary=summary,
            rules=results,
            policy_version=policy.number,
            is_current=deciding is not None
            and (deciding.id, deciding.version) == (row.test_set_id, row.test_set_version),
        )

    def _no_assessment(self, row: RunRow, policy: ReleasePolicyVersion, why: str) -> Assessment:
        return Assessment(
            run_id=row.id,
            status=GateStatus.NOT_MEASURED,
            summary=why,
            rules=(),
            policy_version=policy.number,
            is_current=False,
        )

    # --- What was measured ---

    def _facts(self, row: RunRow, *, inputs: _Inputs | None = None) -> Facts:
        """`inputs` is there for a version. A run alone brings no other run with it."""
        plan = PLAN.validate_python(row.plan)
        in_run = {side.name: side.model_id for side in plan.sides}
        live = self._registry.live(row.line_id) if inputs is None else None
        live_id = inputs.live_id if inputs is not None else (live.id if live else None)
        frontier = self._runs.line_settings(row.line_id).frontier_model_id
        safety_row = inputs.safety_run if inputs is not None else None
        general_row = inputs.general_run if inputs is not None else None
        return Facts(
            run=self._runs.get(row.id),
            test_set=self._test_sets.get(row.test_set_id, row.test_set_version),
            cases=self._runs.subject_cases(row.id),
            live=LiveNow(
                version_id=live_id,
                in_run=in_run.get(SideName.LIVE),
                was_live=inputs is not None and inputs.version.status in _WAS_LIVE,
            ),
            safety=self._safety(inputs, safety_row),
            general=self._general(inputs, general_row),
            judges=[
                report
                for one in (row, safety_row, general_row)
                if one is not None
                for report in self._judge_reports(one)
            ],
            other_frontier=in_run.get(SideName.FRONTIER) not in (None, frontier),
            is_version=inputs is not None,
        )

    def _safety(self, inputs: _Inputs | None, row: RunRow | None) -> SafetyFacts:
        if inputs is None:
            return SafetyFacts(applies=False)
        if inputs.safety_set is None:
            return SafetyFacts(has_set=False)
        if row is None:
            return SafetyFacts()
        run = self._runs.get(row.id)
        return SafetyFacts(
            report=self._runs.safety(row.id, inputs.policy.policy.safety_floors),
            critical_cases=run.critical_cases,
            critical_failures=run.critical_failures,
        )

    def _general(self, inputs: _Inputs | None, row: RunRow | None) -> GeneralFacts:
        if inputs is None:
            return GeneralFacts(applies=False)
        if inputs.general_set is None:
            return GeneralFacts(has_set=False)
        if row is None:
            return GeneralFacts()
        run = self._runs.get(row.id)
        return GeneralFacts(
            report=self._runs.general(
                row.id, limit=inputs.policy.policy.general_limit, decides=inputs.test_set
            ),
            critical_cases=run.critical_cases,
            critical_failures=run.critical_failures,
        )

    def _judges_of(self, row: RunRow) -> list[GraderConfig]:
        info = self._test_sets.info(row.test_set_id, row.test_set_version)
        return [grader for grader in info.graders if grader.kind == "judge"]

    def _judge_reports(self, row: RunRow) -> list[JudgeReport]:
        """How good each judge was at the time of the run, for each version that graded in it."""
        graders = self._judges_of(row)
        if not graders:
            return []
        ended = row.finished_at or self._clock()
        versions = self._answers.judges_used(
            self._runs.subject_answers(row.id), run_id=row.id, until=ended
        )
        return [
            self._judges.report(row.test_set_id, grader, version=version, at=ended)
            for grader in graders
            for version in sorted(versions.get(self._judges.key(grader), {""}))
        ]

    # --- Stored decisions ---

    def _last(self, version_id: str) -> GateRow | None:
        with self._read() as db:
            return db.scalars(
                select(GateRow)
                .where(GateRow.version_id == version_id)
                .order_by(GateRow.id.desc())
                .limit(1)
            ).first()

    def _store(self, decided: GateRow) -> GateRow:
        with self._session() as db:
            # Another thread can have made the same decision in the meantime.
            last = self._last(decided.version_id)
            if last is not None and last.inputs == decided.inputs:
                return last
            db.add(decided)
            self._audit.record(
                "evaluation.gate_decided",
                "version",
                decided.version_id,
                {
                    "gate_id": decided.id,
                    "line_id": decided.line_id,
                    "status": decided.status,
                    "policy_version": decided.policy_version,
                    "run_id": decided.run_id,
                },
                category=AuditCategory.TEST,
                actor=THE_APP,
                session=db,
            )
        if last is None or last.status != decided.status:
            self._publish(
                GATE_CHANGED_TOPIC,
                {
                    "version_id": decided.version_id,
                    "line_id": decided.line_id,
                    "status": decided.status,
                },
            )
        return decided

    def _earlier(self, row: GateRow) -> list[EarlierGate]:
        reasons = {
            version.number: None if version.created_at is None else version.reason
            for version in self._policies.history(row.line_id)
        }
        with self._read() as db:
            rows = db.scalars(
                select(GateRow)
                .where(GateRow.version_id == row.version_id, GateRow.id < row.id)
                .order_by(GateRow.id.desc())
                .limit(EARLIER)
            )
            return [
                EarlierGate(
                    gate_id=old.id,
                    status=GateStatus(old.status),
                    decided_at=old.decided_at,
                    policy_version=old.policy_version,
                    policy_change_reason=reasons.get(old.policy_version),
                    summary=old.summary,
                )
                for old in rows
            ]

    def _result(
        self, row: GateRow, policy: ReleasePolicyVersion, earlier: Sequence[EarlierGate]
    ) -> GateResult:
        return GateResult(
            id=row.id,
            version_id=row.version_id,
            line_id=row.line_id,
            status=GateStatus(row.status),
            summary=row.summary,
            next_step=row.next_step,
            decided_at=row.decided_at,
            rules=_RULES.validate_python(row.rules),
            run_id=row.run_id,
            safety_run_id=row.safety_run_id,
            general_run_id=row.general_run_id,
            test_set_id=row.test_set_id,
            test_set_version=row.test_set_version,
            policy_version=row.policy_version,
            policy_change_reason=None if policy.created_at is None else policy.reason,
            earlier=earlier,
        )


def _verdict(
    results: Sequence[RuleResult], passed_once: bool, *, who: str = "This version"
) -> tuple[GateStatus, str, str]:
    bad = rules.worst_first(results)
    if not bad:
        applied = sum(result.status is RuleStatus.PASSED for result in results)
        warnings = [result for result in results if result.status is RuleStatus.WARNING]
        left_out = len(results) - applied - len(warnings)
        summary = f"{who} passed all {applied} rules that apply."
        if left_out:
            summary += f" {left_out} more {'does' if left_out == 1 else 'do'} not apply."
        if warnings:
            summary += f" Warning: {warnings[0].detail}"
            return (
                GateStatus.PASSED,
                summary,
                "Look at the warning first. Then release it, with a reason.",
            )
        return GateStatus.PASSED, summary, "Release it, with a reason."
    first = bad[0]
    more = len(bad) - 1
    also = f" {more} more {'rule is' if more == 1 else 'rules are'} not met." if more else ""
    next_step = first.next_step or rules.TEST_AGAIN
    unproven = all(result.status is RuleStatus.NOT_MEASURED for result in bad)
    if passed_once and unproven:
        return (
            GateStatus.OUT_OF_DATE,
            f"This version passed before. {first.detail}{also}",
            next_step,
        )
    return GateStatus.NOT_PASSED, f"Not ready: {first.title}. {first.detail}{also}", next_step


def _easier(last: GateRow, policy: ReleasePolicyVersion) -> str:
    """A pass that came with other rules says so, right where everybody reads it."""
    if last.status in _PASSED_ONCE or last.policy_version == policy.number:
        return ""
    return (
        f" It did not pass with version {last.policy_version} of the rules. They were changed "
        f"for this reason: “{policy.reason}”."
    )


def _state(test_set: TestSet | None) -> list[str | int] | None:
    if test_set is None:
        return None
    return [test_set.id, test_set.version, test_set.blind_state.value, test_set.blind_cases]


def _result_digest(row: RunRow | None) -> list[str] | None:
    if row is None:
        return None
    text = json.dumps(row.result, sort_keys=True)
    return [row.id, hashlib.sha256(text.encode()).hexdigest()]

"""A stand-in for the `evaluation` module, with made-up results.

Every name and number here is invented. Use it to build and test your module
before the real one is there:

    from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, PASSED_VERSION_ID, FakeEvaluation

    evaluation = FakeEvaluation()
    evaluation.gate(PASSED_VERSION_ID).passed                                # True
    evaluation.gate("anything else").passed                                  # False
    evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model("small")).score   # 176 of 200

There is one version for each answer of the gate, see the `*_VERSION_ID` names
below. Set your own results with `set_result` and `set_gate`. A run is finished
as soon as it is started, unless you make the fake with `finish_at_once=False`
and then call `finish`.
"""

from __future__ import annotations

import itertools
import json
import math
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from zlib import crc32

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.evaluation import (
    AnswerGrade,
    AnswersNotGradedError,
    AnswerToGrade,
    Assessment,
    BlindLimitReachedError,
    BlindState,
    CaseChange,
    CasePassage,
    CaseResult,
    Difference,
    EvaluationError,
    EvaluationRun,
    GateNotPassedError,
    GateResult,
    GateStatus,
    Interval,
    LiveScore,
    LiveScorer,
    PairedComparison,
    PassageProvider,
    Performance,
    ReferenceKind,
    ReferenceResult,
    Rule,
    RuleResult,
    RuleStatus,
    RunComparison,
    RunNotFoundError,
    RunState,
    Score,
    SliceInfo,
    SliceResult,
    SourcedCase,
    Subject,
    SubjectKind,
    SubjectNotUsableError,
    TestSet,
    TestSetKind,
    TestSetNotFoundError,
)
from nx_engine.contracts.llm import CallContext, CancelToken, Message

IS_FAKE = True

CLAIMS_LINE_ID = "01900000-0000-7000-8000-000000000011"
"""The same line as in `nx_engine.fakes.projects`."""

CLAIMS_TEST_SET_ID = "01900000-0000-7000-8000-000000001601"
DOCUMENT_ID = "01900000-0000-7000-8000-000000001690"
"""A made-up document that two cases of `CLAIMS_TEST_SET_ID` rest on."""
SMALL_TEST_SET_ID = "01900000-0000-7000-8000-000000001602"
"""Only 12 cases: every result is "not enough cases"."""

PASSED_VERSION_ID = "01900000-0000-7000-8000-000000001611"
FAILED_CRITICAL_VERSION_ID = "01900000-0000-7000-8000-000000001612"
TOO_FEW_CASES_VERSION_ID = "01900000-0000-7000-8000-000000001613"
NOT_MEASURED_VERSION_ID = "01900000-0000-7000-8000-000000001614"
OUT_OF_DATE_VERSION_ID = "01900000-0000-7000-8000-000000001615"

_NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
_FLOOR = 0.8


@dataclass(frozen=True, slots=True)
class _Scripted:
    passed: int
    cases: int
    latency_p95_ms: int | None
    cost_micros: int | None
    before: int | None = None


def _at_most(k: int, n: int, p: float) -> float:
    """The chance of k or fewer hits in n tries."""
    if p <= 0:
        return 1.0
    if p >= 1:
        return 1.0 if k >= n else 0.0
    return math.fsum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))


def _upper(k: int, n: int, alpha: float) -> float:
    """The Clopper-Pearson upper limit for a rate, found by halving."""
    if k >= n:
        return 1.0
    low, high = k / n, 1.0
    for _ in range(50):
        middle = (low + high) / 2
        low, high = (middle, high) if _at_most(k, n, middle) > alpha else (low, middle)
    return high


def make_score(passed: int, cases: int, *, errors: int = 0) -> Score:
    """A `Score` with the same kind of interval as the real module gives."""
    if cases == 0:
        return Score(cases=0, passed=0, failed=0, errors=0, rate=None, interval=None)
    missed = cases - passed
    return Score(
        cases=cases,
        passed=passed,
        failed=missed - errors,
        errors=errors,
        rate=passed / cases,
        interval=Interval(
            low=1 - _upper(missed, cases, 0.025),
            high=_upper(passed, cases, 0.025),
            confidence=0.95,
            method="Clopper-Pearson",
        ),
        failure_limit=_upper(missed, cases, 0.05),
    )


def _compare(ours: Score, theirs: Score) -> PairedComparison:
    """As if each case that one of them passed were also passed by the better one."""
    cases = min(ours.cases, theirs.cases)
    fixed, broken = max(0, ours.passed - theirs.passed), max(0, theirs.passed - ours.passed)
    if fixed + broken >= 6:  # The fewest for a clear result in a sign test with 95%.
        difference = Difference.BETTER if fixed else Difference.WORSE
    elif cases < 30:
        difference = Difference.NOT_ENOUGH_CASES
    else:
        difference = Difference.NO_CLEAR_DIFFERENCE
    return PairedComparison(
        difference=difference,
        cases=cases,
        fixed=fixed,
        broken=broken,
        both_passed=min(ours.passed, theirs.passed),
        both_failed=max(0, cases - max(ours.passed, theirs.passed)),
        change=(fixed - broken) / cases if cases else None,
        interval=None,
        detail=f"Sample: {fixed} of {cases} cases got better and {broken} got worse.",
    )


def _sourced_cases() -> list[SourcedCase]:
    return [
        SourcedCase(
            id=f"01900000-0000-7000-8000-0000000016{number}",
            key=f"01900000-0000-7000-8000-0000000016{number + 10}",
            test_set_id=CLAIMS_TEST_SET_ID,
            test_set_version=1,
            is_blind=is_blind,
            question=f"Sample question about limit {number}?",
            reference="Sample: 1,000 EUR",
            slice="Sample: Motor",
            critical=False,
            passages=(
                CasePassage(
                    document_id=DOCUMENT_ID,
                    document_version="1",
                    text="Sample: the limit is 1,000 EUR.",
                    document_name="Sample guide.pdf",
                    page=4,
                ),
            ),
        )
        for number, is_blind in ((71, False), (72, True))
    ]


class _BusyError(EvaluationError):
    code = "evaluation.test_set_busy"
    next_step = "Wait until it has finished, or cancel it. Then try again."


def _without_text(passages: Sequence[CasePassage]) -> tuple[CasePassage, ...]:
    return tuple(replace(it, text=None) for it in passages)


def _test_sets() -> list[TestSet]:
    claims = TestSet(
        id=CLAIMS_TEST_SET_ID,
        line_id=CLAIMS_LINE_ID,
        name="Sample: Claims triage cases",
        version=2,
        created_at=_NOW,
        open_cases=200,
        blind_cases=100,
        critical_cases=8,
        blind_state=BlindState.BLIND,
        blind_runs_used=1,
        blind_run_limit=10,
        slices=(
            SliceInfo(name="Sample: Motor", cases=150),
            SliceInfo(name="Sample: Household", cases=130),
            SliceInfo(
                name="Sample: Travel",
                cases=20,
                warning="Only 20 cases. Fewer than 30 say little about a category.",
            ),
        ),
    )
    small = replace(
        claims,
        id=SMALL_TEST_SET_ID,
        name="Sample: A test set that is too small",
        version=1,
        open_cases=12,
        blind_cases=0,
        critical_cases=0,
        blind_state=BlindState.NONE,
        blind_runs_used=0,
        slices=(
            SliceInfo(
                name="Sample: Motor",
                cases=12,
                warning="Only 12 cases. Fewer than 30 say little about a category.",
            ),
        ),
    )
    return [claims, small]


def _rule(rule: Rule, status: RuleStatus, title: str, detail: str, **more: object) -> RuleResult:
    return RuleResult(rule=rule, status=status, title=title, detail=detail, **more)  # type: ignore[arg-type]


def _gates() -> list[GateResult]:
    critical_ok = _rule(
        Rule.CRITICAL_CASES,
        RuleStatus.PASSED,
        "No critical case fails",
        "Sample: 8 of 8 critical cases passed.",
        value=0,
        limit=0,
        unit="cases",
        distance=0,
    )
    floor_ok = _rule(
        Rule.SLICE_FLOOR,
        RuleStatus.PASSED,
        "Motor passes at least 80%",
        "Sample: 147 of 150 cases passed. The true rate is at least 94.9%.",
        value=0.949,
        limit=_FLOOR,
        unit="rate",
        distance=0.149,
        slice="Sample: Motor",
    )
    passed = GateResult(
        id="01900000-0000-7000-8000-000000001621",
        version_id=PASSED_VERSION_ID,
        line_id=CLAIMS_LINE_ID,
        status=GateStatus.PASSED,
        summary="Sample: this version passed every rule and can be released.",
        next_step="Release it, with a reason.",
        decided_at=_NOW,
        rules=(critical_ok, floor_ok),
        run_id="01900000-0000-7000-8000-000000001631",
        test_set_id=CLAIMS_TEST_SET_ID,
        test_set_version=2,
        policy_version=1,
    )
    return [
        passed,
        replace(
            passed,
            id="01900000-0000-7000-8000-000000001622",
            version_id=FAILED_CRITICAL_VERSION_ID,
            status=GateStatus.NOT_PASSED,
            summary="Sample: not released, because 1 of 8 critical cases failed.",
            next_step="Open the failed case, add better examples and train a new candidate.",
            rules=(
                replace(
                    critical_ok,
                    status=RuleStatus.FAILED,
                    detail="Sample: 1 of 8 critical cases failed. None may fail.",
                    value=1,
                    distance=-1,
                ),
                floor_ok,
            ),
        ),
        replace(
            passed,
            id="01900000-0000-7000-8000-000000001623",
            version_id=TOO_FEW_CASES_VERSION_ID,
            status=GateStatus.NOT_PASSED,
            summary="Sample: not released, because “Travel” has too few cases.",
            next_step="Add at least 2 cases to “Travel”.",
            rules=(
                critical_ok,
                replace(
                    floor_ok,
                    status=RuleStatus.NOT_ENOUGH_CASES,
                    title="Travel passes at least 80%",
                    detail="Sample: 12 of 12 cases passed. That shows only that the true rate "
                    "is at least 77.9%.",
                    value=0.779,
                    distance=-0.021,
                    slice="Sample: Travel",
                    next_step="Add at least 2 cases to “Travel”.",
                ),
            ),
        ),
        _not_measured(NOT_MEASURED_VERSION_ID, CLAIMS_LINE_ID),
        replace(
            passed,
            id="01900000-0000-7000-8000-000000001625",
            version_id=OUT_OF_DATE_VERSION_ID,
            status=GateStatus.OUT_OF_DATE,
            summary="Sample: this version passed, but the test set has changed since then.",
            next_step="Run the test again with the new version of the test set.",
            test_set_version=1,
        ),
    ]


def _not_measured(version_id: str, line_id: str | None = None) -> GateResult:
    return GateResult(
        id="01900000-0000-7000-8000-000000001624",
        version_id=version_id,
        line_id=line_id,
        status=GateStatus.NOT_MEASURED,
        summary="Sample: this version was never tested, so it cannot be released.",
        next_step="Start a test run for this version.",
        decided_at=_NOW,
    )


class FakeEvaluation:
    """Keeps everything in memory. Nothing is saved, and no model is called."""

    is_fake = True

    def __init__(self, *, finish_at_once: bool = True) -> None:
        self.finish_at_once = finish_at_once
        self.test_sets = {t.id: t for t in _test_sets()}
        self.gates = {g.version_id: g for g in _gates()}
        self.runs: dict[str, EvaluationRun] = {}
        self.hidden_rows: set[str] = set()
        self.sourced = {case.key: case for case in _sourced_cases()}
        """The cases of `CLAIMS_TEST_SET_ID` that name `DOCUMENT_ID`, one of them blind."""
        self.earlier: dict[str, SourcedCase] = {}
        """Cases that `change_cases` has removed, so only earlier versions have them."""
        self.busy_test_sets: set[str] = set()
        """Test sets with a test run that has not finished, so `delete_cases` refuses."""
        self.versions_without_leak_texts: set[str] = set()
        self.live_problem: str | None = None
        """Set it, and no live answer can be scored."""
        self.grading_problem: str | None = None
        """Set it, and `judge_models` and `grade_answers` raise AnswersNotGradedError with it."""
        self.providers: dict[str, PassageProvider] = {}
        self._scripted: dict[str, _Scripted] = {}
        self._keys: dict[str, str] = {}
        self._numbers = itertools.count(1)

    # --- Set your own results ---

    def set_result(
        self,
        model_or_version_id: str,
        *,
        passed: int,
        cases: int = 200,
        latency_p95_ms: int | None = 900,
        cost_micros: int | None = 40_000,
        before: int | None = None,
    ) -> None:
        """What the next runs of this model or version give. `before` is how many cases its base
        model passes, for a run about safety or general skills."""
        self._scripted[model_or_version_id] = _Scripted(
            passed, cases, latency_p95_ms, cost_micros, before
        )

    def set_gate(self, version_id: str, status: GateStatus) -> GateResult:
        """Give a version of your own the sample answer with this status."""
        sample = {
            GateStatus.PASSED: PASSED_VERSION_ID,
            GateStatus.NOT_PASSED: FAILED_CRITICAL_VERSION_ID,
            GateStatus.NOT_MEASURED: NOT_MEASURED_VERSION_ID,
            GateStatus.OUT_OF_DATE: OUT_OF_DATE_VERSION_ID,
        }[status]
        result = replace(next(g for g in _gates() if g.version_id == sample), version_id=version_id)
        self.gates[version_id] = result
        return result

    def finish(self, run_id: str, *, failure_reason: str | None = None) -> EvaluationRun:
        """End a run that is still queued, for `finish_at_once=False`."""
        run = self.get_run(run_id)
        if run.is_finished:
            return run
        if failure_reason is not None:
            run = replace(
                run, state=RunState.FAILED, failure_reason=failure_reason, finished_at=_NOW
            )
        else:
            run = self._finished(run)
        self.runs[run_id] = run
        return run

    # --- The contract ---

    def run(
        self,
        test_set_id: str,
        subject: Subject,
        *,
        test_set_version: int | None = None,
        include_blind: bool = False,
        ask_again: bool = False,
        trigger: str = "",
        idempotency_key: str | None = None,
    ) -> EvaluationRun:
        if idempotency_key is not None and idempotency_key in self._keys:
            return self.runs[self._keys[idempotency_key]]
        test_set = self.get_test_set(test_set_id, version=test_set_version)
        if subject.kind is SubjectKind.RETRIEVAL and subject.passage_provider not in self.providers:
            raise SubjectNotUsableError(
                f"No module registered passages under the name “{subject.passage_provider}”."
            )
        include_blind = include_blind and test_set.blind_cases > 0
        if include_blind:
            if test_set.blind_runs_used >= test_set.blind_run_limit:
                raise BlindLimitReachedError(
                    f"The blind part of “{test_set.name}” was used "
                    f"{test_set.blind_runs_used} times, and {test_set.blind_run_limit} are allowed."
                )
            test_set = replace(test_set, blind_runs_used=test_set.blind_runs_used + 1)
            self.test_sets[test_set.id] = test_set
        total = test_set.open_cases + (test_set.blind_cases if include_blind else 0)
        run = EvaluationRun(
            id=f"01900000-0000-7000-9000-{next(self._numbers):012d}",
            line_id=test_set.line_id,
            test_set_id=test_set.id,
            test_set_version=test_set.version,
            subject=subject,
            state=RunState.QUEUED,
            included_blind=include_blind,
            created_at=_NOW,
            cases_total=total,
        )
        if self.finish_at_once:
            run = self._finished(run)
        self.runs[run.id] = run
        if idempotency_key is not None:
            self._keys[idempotency_key] = run.id
        return run

    def _finished(self, run: EvaluationRun) -> EvaluationRun:
        total = run.cases_total
        key = run.subject.version_id or run.subject.model_id or ""
        scripted = self._scripted.get(key, _Scripted(round(total * 0.88), total, 900, 40_000))
        score = make_score(scripted.passed, scripted.cases)
        enough = scripted.cases >= 30
        if self.test_sets[run.test_set_id].kind is not TestSetKind.QUALITY:
            return self._against_base(run, scripted, score)
        return replace(
            run,
            state=RunState.SUCCEEDED,
            started_at=_NOW,
            finished_at=_NOW,
            cases_done=scripted.cases,
            cases_total=scripted.cases,
            score=score,
            slices=(SliceResult(name="Sample: Motor", score=score, enough_cases=enough),),
            against_frontier=self._against_frontier(score),
            against_live=ReferenceResult(
                reference=ReferenceKind.LIVE,
                available=False,
                unavailable_reason="Sample: there is no live version yet.",
            ),
            performance=Performance(
                latency_p50_ms=None
                if scripted.latency_p95_ms is None
                else scripted.latency_p95_ms // 2,
                latency_p95_ms=scripted.latency_p95_ms,
                cost_micros=scripted.cost_micros,
                cost_per_1000_cases_micros=None
                if scripted.cost_micros is None or scripted.cases == 0
                else scripted.cost_micros * 1000 // scripted.cases,
                currency=None if scripted.cost_micros is None else "USD",
            ),
            warnings=("Sample data: these results are made up.",),
        )

    def _against_base(self, run: EvaluationRun, scripted: _Scripted, score: Score) -> EvaluationRun:
        """Before and after tuning, with the same result in every group."""
        before = make_score(
            scripted.passed if scripted.before is None else scripted.before, scripted.cases
        )
        comparison = _compare(score, before)
        return replace(
            run,
            state=RunState.SUCCEEDED,
            started_at=_NOW,
            finished_at=_NOW,
            cases_done=scripted.cases,
            cases_total=scripted.cases,
            score=score,
            slices=tuple(
                SliceResult(
                    name=part.name,
                    score=score,
                    enough_cases=scripted.cases >= 30,
                    against_base=comparison,
                )
                for part in self.test_sets[run.test_set_id].slices
            ),
            against_base=ReferenceResult(
                reference=ReferenceKind.BASE,
                available=True,
                label="Sample: the model before tuning",
                reference_score=before,
                comparison=comparison,
            ),
            warnings=("Sample data: these results are made up.",),
        )

    def _against_frontier(self, score: Score) -> ReferenceResult:
        """The made-up frontier model passes one case that the subject misses, if there is one."""
        broken = min(1, score.cases - score.passed)
        reference = make_score(score.passed + broken, score.cases)
        enough = score.cases >= 30
        return ReferenceResult(
            reference=ReferenceKind.FRONTIER,
            available=True,
            label="Sample: frontier model",
            model_version="sample-frontier-2026-12-01",
            answered_from=_NOW,
            answered_until=_NOW,
            answers_reused=score.cases,
            reference_score=reference,
            performance=Performance(
                latency_p50_ms=1_100,
                latency_p95_ms=2_400,
                cost_micros=9_000 * score.cases,
                cost_per_1000_cases_micros=9_000_000,
                currency="USD",
            ),
            comparison=PairedComparison(
                difference=Difference.NO_CLEAR_DIFFERENCE
                if enough
                else Difference.NOT_ENOUGH_CASES,
                cases=score.cases,
                fixed=0,
                broken=broken,
                both_passed=score.passed,
                both_failed=score.cases - score.passed - broken,
                change=None if score.cases == 0 else -broken / score.cases,
                interval=None,
                detail="Sample: no clear difference from the frontier model."
                if enough
                else "Sample: there are not enough cases for a comparison.",
            ),
        )

    def get_run(self, run_id: str) -> EvaluationRun:
        try:
            return self.runs[run_id]
        except KeyError:
            raise RunNotFoundError(f"There is no test run with the ID {run_id}.") from None

    def list_runs(
        self, line_id: str, *, version_id: str | None = None, limit: int = 50
    ) -> list[EvaluationRun]:
        found = [
            run
            for run in reversed(self.runs.values())
            if run.line_id == line_id and version_id in (None, run.subject.version_id)
        ]
        return found[:limit]

    def compare_runs(self, run_id: str, reference_run_id: str) -> RunComparison:
        run, reference = self.get_run(run_id), self.get_run(reference_run_id)
        same = (
            run.test_set_id == reference.test_set_id
            and run.test_set_version == reference.test_set_version
            and run.included_blind == reference.included_blind
        )
        if not same or run.score is None or reference.score is None:
            nothing = _compare(make_score(0, 0), make_score(0, 0))
            detail = "Sample: there is no comparison, because the two runs were not alike."
            return RunComparison(
                overall=replace(nothing, difference=Difference.NOT_COMPARABLE, detail=detail)
            )
        theirs = {part.name: part.score for part in reference.slices}
        return RunComparison(
            overall=_compare(run.score, reference.score),
            slices={
                part.name: _compare(part.score, theirs[part.name])
                for part in run.slices
                if part.name in theirs
            },
        )

    def case_results(self, run_id: str) -> list[CaseResult]:
        """The three cases of `export_test_set`. Two of three pass, as long as the run has a score."""
        run = self.get_run(run_id)
        if run.score is None:
            raise EvaluationError("The run has no result yet.", next_step="Wait for its end.")
        _, *lines = self.export_test_set(run.test_set_id, run.test_set_version)
        cases = [json.loads(line) for line in lines]
        return [
            CaseResult(key=case["key"], slice=case["slice"], passed=number % 3 != 0)
            for number, case in enumerate(cases, 1)
        ]

    def cancel_run(self, run_id: str) -> EvaluationRun:
        run = self.get_run(run_id)
        if not run.is_finished:
            run = replace(
                run,
                state=RunState.CANCELLED,
                finished_at=_NOW,
                failure_reason="Sample: the run was cancelled.",
            )
            self.runs[run_id] = run
        return run

    def gate(self, version_id: str) -> GateResult:
        return self.gates.get(version_id) or _not_measured(version_id)

    def require_passed(self, version_id: str) -> GateResult:
        result = self.gate(version_id)
        if not result.passed:
            raise GateNotPassedError(result)
        return result

    def assess(self, run_id: str) -> Assessment:
        run = self.get_run(run_id)
        if run.state is not RunState.SUCCEEDED or run.score is None:
            return Assessment(
                run_id=run_id,
                status=GateStatus.NOT_MEASURED,
                summary="Sample: this run has no result, so nothing passed.",
                rules=(),
                policy_version=1,
            )
        score = run.score
        shown = 0.0 if score.failure_limit is None else 1 - score.failure_limit
        if score.rate is not None and score.rate < _FLOOR:
            status, summary = RuleStatus.FAILED, "Sample: too many cases failed."
        elif shown < _FLOOR:
            status, summary = RuleStatus.NOT_ENOUGH_CASES, "Sample: there are too few cases."
        else:
            status, summary = RuleStatus.PASSED, "Sample: every rule passed."
        return Assessment(
            run_id=run_id,
            status=GateStatus.PASSED if status is RuleStatus.PASSED else GateStatus.NOT_PASSED,
            summary=summary,
            rules=(
                _rule(
                    Rule.SLICE_FLOOR,
                    status,
                    "Motor passes at least 80%",
                    f"Sample: {score.passed} of {score.cases} cases passed.",
                    value=shown,
                    limit=_FLOOR,
                    unit="rate",
                    distance=shown - _FLOOR,
                    slice="Sample: Motor",
                ),
            ),
            policy_version=1,
        )

    def add_general_set(self, line_id: str) -> TestSet:
        for test_set in self.list_test_sets(line_id):
            if test_set.kind is TestSetKind.GENERAL:
                return test_set
        made = TestSet(
            id=f"01900000-0000-7000-a000-{next(self._numbers):012d}",
            line_id=line_id,
            name="Sample: General skills",
            kind=TestSetKind.GENERAL,
            version=1,
            created_at=_NOW,
            open_cases=300,
            blind_cases=0,
            critical_cases=0,
            blind_state=BlindState.NONE,
            blind_runs_used=0,
            blind_run_limit=10,
            slices=(
                SliceInfo(name="Following instructions", cases=100),
                SliceInfo(name="Language", cases=100),
                SliceInfo(name="Simple reasoning", cases=100),
            ),
        )
        self.test_sets[made.id] = made
        return made

    def get_test_set(self, test_set_id: str, *, version: int | None = None) -> TestSet:
        test_set = self.test_sets.get(test_set_id)
        if test_set is None or not 1 <= (version or test_set.version) <= test_set.version:
            raise TestSetNotFoundError(f"There is no test set with the ID {test_set_id}.")
        return test_set if version is None else replace(test_set, version=version)

    def list_test_sets(self, line_id: str) -> Sequence[TestSet]:
        return [t for t in self.test_sets.values() if t.line_id == line_id]

    def export_test_set(self, test_set_id: str, version: int | None = None) -> Iterator[str]:
        """The head and three made-up cases, and one more after `open_blind`."""
        test_set = self.get_test_set(test_set_id, version=version)
        hidden = test_set.blind_cases if test_set.blind_state is BlindState.BLIND else 0
        head = {
            "format": "nx.test_set/v1",
            "name": test_set.name,
            "kind": test_set.kind.value,
            "test_set_id": test_set.id,
            "version": test_set.version,
            "graders": [{"id": "same", "kind": "exact", "name": "Same text", "settings": {}}],
            "blind_cases_left_out": hidden,
        }
        opened = test_set.blind_state is BlindState.OPENED
        cases = [
            {
                "key": f"sample-case-{number}",
                "question": f"Sample question {number}?",
                "reference": "Sample answer",
                "slice": "Sample: Motor",
            }
            for number in range(1, 5 if opened else 4)
        ]
        return iter([json.dumps(line, ensure_ascii=False) for line in (head, *cases)])

    def open_blind(self, test_set_id: str, version: int, *, reason: str) -> TestSet:
        test_set = self.get_test_set(test_set_id, version=version)
        if not reason.strip() or test_set.blind_cases == 0:
            raise EvaluationError("Sample: this needs blind cases and a reason.")
        current = replace(self.test_sets[test_set_id], blind_state=BlindState.OPENED)
        self.test_sets[test_set_id] = current
        return replace(current, version=version)

    def cases_from(
        self, line_id: str, document_ids: Collection[str], *, earlier: bool = False
    ) -> Sequence[SourcedCase]:
        """With `earlier`, also those that `change_cases` has removed."""
        return [
            replace(case, question=None, reference=None, passages=_without_text(case.passages))
            if case.is_blind
            else case
            for case in (*self.sourced.values(), *(self.earlier.values() if earlier else ()))
            if self.get_test_set(case.test_set_id).line_id == line_id
            and any(it.document_id in document_ids for it in case.passages)
        ]

    def cases_with(
        self, line_id: str, texts: Collection[str], *, reason: str
    ) -> Sequence[SourcedCase]:
        wanted = [text.strip().casefold() for text in texts if text.strip()]
        if not wanted or not reason.strip():
            raise EvaluationError("Sample: this needs a text and a reason.")
        return [
            replace(case, question=None, reference=None, passages=()) if case.is_blind else case
            for case in (*self.sourced.values(), *self.earlier.values())
            if self.get_test_set(case.test_set_id).line_id == line_id
            and any(
                f" {text}" in f" {part}".casefold()
                for text in wanted
                for part in (
                    case.question or "",
                    case.reference or "",
                    *(it.text or "" for it in case.passages),
                )
            )
        ]

    def delete_cases(self, test_set_id: str, keys: Collection[str], *, reason: str) -> TestSet:
        now = self.get_test_set(test_set_id)
        known = {**self.earlier, **self.sourced}
        cases = [known.get(key) for key in dict.fromkeys(keys)]
        if not cases or not reason.strip():
            raise EvaluationError("Sample: this needs a case and a reason.")
        if any(case is None or case.test_set_id != test_set_id for case in cases):
            raise EvaluationError("Sample: the test set never had one of these cases.")
        if self.busy_test_sets & {test_set_id}:
            raise _BusyError("Sample: a test run with this test set has not finished yet.")
        for key in keys:
            self.earlier.pop(key, None)
        gone = [case for key in dict.fromkeys(keys) if (case := self.sourced.pop(key, None))]
        if not gone:
            return now
        blind = sum(case.is_blind for case in gone)
        made = replace(
            now,
            version=now.version + 1,
            open_cases=now.open_cases - len(gone) + blind,
            blind_cases=now.blind_cases - blind,
        )
        self.test_sets[test_set_id] = made
        return made

    def forget_leak_texts(self, version_ids: Collection[str], *, reason: str) -> int:
        """There are no made-up leak tests, so it only remembers the versions."""
        if not reason.strip():
            raise EvaluationError("Sample: this needs a reason.")
        self.versions_without_leak_texts.update(version_ids)
        return 0

    def change_cases(
        self, test_set_id: str, changes: Sequence[CaseChange], *, reason: str
    ) -> TestSet:
        now = self.get_test_set(test_set_id)
        own = {key: it for key, it in self.sourced.items() if it.test_set_id == test_set_id}
        for change in changes:
            old = own.get(change.key or "")
            if (change.key or change.remove) and (old is None or old.is_blind):
                raise EvaluationError("Sample: this case is blind, or not in the test set.")
            if not change.remove and not change.question.strip():
                raise EvaluationError("Sample: a case needs a question.")
        if not changes or not reason.strip():
            raise EvaluationError("Sample: this needs a change and a reason.")
        difference = 0
        for change in changes:
            key = change.key or f"01900000-0000-7000-a000-{next(self._numbers):012d}"
            difference += (change.key is None) - change.remove
            old = self.sourced.pop(key, None)
            if old is not None and change.remove:
                self.earlier[key] = replace(old, in_use=False)
            if not change.remove:
                self.sourced[key] = SourcedCase(
                    id=f"01900000-0000-7000-a000-{next(self._numbers):012d}",
                    key=key,
                    test_set_id=test_set_id,
                    test_set_version=now.version + 1,
                    is_blind=False,
                    question=change.question,
                    reference=change.reference,
                    slice=change.slice or (old.slice if old else "not assigned"),
                    critical=old.critical if old else False,
                    passages=change.passages,
                )
        made = replace(now, version=now.version + 1, open_cases=now.open_cases + difference)
        self.test_sets[test_set_id] = made
        return made

    def blind_case(self, case_id: str, *, reason: str) -> SourcedCase:
        case = next((it for it in self.sourced.values() if it.id == case_id), None)
        if case is None or not reason.strip():
            raise EvaluationError("Sample: this needs a case and a reason.")
        if not case.is_blind:
            return case
        now = self.test_sets[case.test_set_id]
        self.test_sets[now.id] = replace(
            now,
            version=now.version + 1,
            open_cases=now.open_cases + 1,
            blind_cases=now.blind_cases - 1,
        )
        shown = replace(case, is_blind=False, test_set_version=now.version + 1)
        self.sourced[case.key] = shown
        return shown

    def import_test_set(self, line_id: str, lines: Iterable[str], *, note: str) -> TestSet:
        """Counts the cases, and keeps none of their text."""
        try:
            head, *cases = [json.loads(line) for line in lines if line.strip()]
            name = str(head["name"])
        except (KeyError, TypeError, ValueError):
            raise EvaluationError("Sample: this is not an export of a test set.") from None
        if not cases or not note.strip():
            raise EvaluationError("Sample: an import needs a case and a note.")
        counts = Counter(str(case.get("slice", "not assigned")) for case in cases)
        made = TestSet(
            id=f"01900000-0000-7000-a000-{next(self._numbers):012d}",
            line_id=line_id,
            name=name,
            version=1,
            created_at=_NOW,
            open_cases=len(cases),
            blind_cases=0,
            critical_cases=sum(bool(case.get("critical")) for case in cases),
            blind_state=BlindState.NONE,
            blind_runs_used=0,
            blind_run_limit=10,
            slices=tuple(SliceInfo(name=slice, cases=n) for slice, n in sorted(counts.items())),
        )
        self.test_sets[made.id] = made
        return made

    def judge_models(self, test_set_id: str, *, version: int | None = None) -> Sequence[str]:
        """The made-up test sets compare texts, so no model is asked."""
        self.get_test_set(test_set_id, version=version)
        if self.grading_problem is not None:
            raise AnswersNotGradedError(self.grading_problem)
        return ()

    def grade_answers(
        self,
        test_set_id: str,
        answers: Sequence[AnswerToGrade],
        *,
        version: int | None = None,
        purpose: Purpose = Purpose.JUDGE_REPORTING,
        context: CallContext | None = None,
        cancel: CancelToken | None = None,
    ) -> Sequence[AnswerGrade]:
        """Right when it is the same text as the reference, without spaces at the ends."""
        self.judge_models(test_set_id, version=version)
        if cancel is not None and cancel.cancelled:
            return [AnswerGrade(passed=None, reason="Sample: stopped.") for _ in answers]
        return [
            AnswerGrade(
                passed=(same := one.answer.strip() == one.reference.strip()),
                reason="Sample: the same text." if same else "Sample: another text.",
            )
            for one in answers
        ]

    def live_scorer(self, line_id: str) -> LiveScorer:
        if self.live_problem is None:
            return LiveScorer()
        return LiveScorer(problem=self.live_problem, next_step="Compare the judge with people.")

    def score_live_answer(
        self,
        line_id: str,
        messages: Sequence[Message],
        answer: str,
        *,
        job_id: str,
        local_only: bool = False,
        cancel: CancelToken | None = None,
    ) -> LiveScore:
        """About five of six answers are good. The same answer always gets the same score."""
        if self.live_problem is not None:
            raise EvaluationError(self.live_problem, next_step="Compare the judge with people.")
        return LiveScore(
            is_good=crc32(answer.encode()) % 6 > 0,
            reason="Sample: made-up reason.",
            reference_key="sample-frontier-2026-12-01",
            reference_name="Sample: frontier model",
            judge_key="sample-judge",
            judge_name="Sample: judge",
        )

    def score_live_answers(
        self,
        line_id: str,
        messages: Sequence[Message],
        answers: Sequence[str],
        *,
        job_id: str,
        local_only: bool = False,
        cancel: CancelToken | None = None,
    ) -> tuple[LiveScore, ...]:
        return tuple(
            self.score_live_answer(line_id, messages, answer, job_id=job_id) for answer in answers
        )

    def hidden_dataset_rows(self) -> frozenset[str]:
        return frozenset(self.hidden_rows)

    def register_passage_provider(self, name: str, provider: PassageProvider) -> None:
        self.providers[name] = provider

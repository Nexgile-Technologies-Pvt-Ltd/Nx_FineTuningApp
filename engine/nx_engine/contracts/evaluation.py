"""What the `evaluation` module offers the other modules.

Two calls matter most:

    evaluation.run(test_set_id, subject)   test a model, a prompt or a version
    evaluation.gate(version_id)            may this version be released?

**Serving and the router ask the gate too.** Use `gate(version_id).passed`, or
`require_passed(version_id)`, which raises. Both fail closed: an unknown version,
a version without a test, a thin sample and an outdated pass all count as "not
passed". The answer can change, for example when the test set changes, so ask
again instead of keeping it. `gate` never calls a model, so it is quick.

`run` returns at once with a queued run. Follow it with `get_run`, or subscribe
to the topic `evaluation.run.finished`. A change of a gate is published on
`evaluation.gate.changed`.

**Blind cases never leave this module.** Nothing here returns the text of one,
only totals.

Rates are fractions from 0 to 1. Times are UTC. Money is whole millionths of the
currency unit.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.llm import CallContext, CancelToken, Message

RUN_FINISHED_TOPIC = "evaluation.run.finished"
"""Data: `run_id`, `test_set_id`, `line_id`, `state`."""

GATE_CHANGED_TOPIC = "evaluation.gate.changed"
"""Data: `version_id`, `line_id`, `status`."""


# --- Errors ---------------------------------------------------------------


class EvaluationError(Exception):
    """Every error names a stable code, a plain sentence and a next step."""

    code = "evaluation.error"
    next_step = "Try again. If it happens again, look at the run log."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


class TestSetNotFoundError(EvaluationError):
    __test__ = False  # Not a test class, although pytest would think so.

    code = "evaluation.test_set_not_found"
    next_step = "Choose a test set that is in the list of this model line."


class RunNotFoundError(EvaluationError):
    code = "evaluation.run_not_found"
    next_step = "Choose a run that is in the list of this model line."


class BlindLimitReachedError(EvaluationError):
    """The blind part has been used as often as allowed."""

    code = "evaluation.blind_limit_reached"
    next_step = "Replace the used blind cases with new blind cases. Then the count starts again."


class SubjectNotUsableError(EvaluationError):
    """The subject cannot be tested, for example because its model is unknown."""

    code = "evaluation.subject_not_usable"
    next_step = "Check the model or the version, then start the run again."


class AnswersNotGradedError(EvaluationError):
    """The graders of this test set cannot decide about single answers now, for example because
    nobody compared the judge with people. Another answer would not help."""

    code = "evaluation.answers_not_graded"
    next_step = "Open the test set and look at its graders."


class GateNotPassedError(EvaluationError):
    """Raised by `require_passed`. `result` holds every rule with its value and limit."""

    code = "evaluation.gate_not_passed"
    next_step = "Open the gate report, and fix the rules that did not pass."

    def __init__(self, result: GateResult) -> None:
        super().__init__(result.summary, next_step=result.next_step)
        self.result = result


# --- What is tested -------------------------------------------------------


class SubjectKind(StrEnum):
    VERSION = "version"
    """A registered model version: a candidate or the live one."""
    STOCK_MODEL = "stock_model"
    """An untuned model from the catalogue."""
    HOSTED_MODEL = "hosted_model"
    """A model at an outside provider."""
    PROMPT = "prompt"
    """A model from the catalogue or a provider, with the prompt under test."""
    RETRIEVAL = "retrieval"
    """A model that also gets passages from a registered `PassageProvider`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerSettings:
    """How answers are made. They are stored with every run."""

    temperature: float = 0.0
    max_output_tokens: int = 1024
    seed: int | None = 0
    repeats: int = 1
    """How often each case is asked. A case passes when more than half of its answers pass."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Subject:
    """Use the class methods. They set the fields that belong together."""

    kind: SubjectKind
    label: str
    """The name on the screen."""
    version_id: str | None = None
    model_id: str | None = None
    prompt: str | None = None
    """The system prompt. Left out, the test set's own prompt is used."""
    passage_provider: str | None = None
    settings: AnswerSettings = field(default_factory=AnswerSettings)

    @classmethod
    def version(
        cls, version_id: str, *, label: str = "", settings: AnswerSettings | None = None
    ) -> Subject:
        return cls(
            kind=SubjectKind.VERSION,
            version_id=version_id,
            label=label or version_id,
            settings=settings or AnswerSettings(),
        )

    @classmethod
    def stock_model(
        cls, model_id: str, *, label: str = "", settings: AnswerSettings | None = None
    ) -> Subject:
        return cls(
            kind=SubjectKind.STOCK_MODEL,
            model_id=model_id,
            label=label or model_id,
            settings=settings or AnswerSettings(),
        )

    @classmethod
    def hosted_model(
        cls, model_id: str, *, label: str = "", settings: AnswerSettings | None = None
    ) -> Subject:
        return cls(
            kind=SubjectKind.HOSTED_MODEL,
            model_id=model_id,
            label=label or model_id,
            settings=settings or AnswerSettings(),
        )

    @classmethod
    def with_prompt(
        cls,
        model_id: str,
        prompt: str,
        *,
        label: str = "",
        settings: AnswerSettings | None = None,
    ) -> Subject:
        return cls(
            kind=SubjectKind.PROMPT,
            model_id=model_id,
            prompt=prompt,
            label=label or f"{model_id} with a prompt",
            settings=settings or AnswerSettings(),
        )

    @classmethod
    def with_retrieval(
        cls,
        model_id: str,
        passage_provider: str,
        *,
        prompt: str | None = None,
        label: str = "",
        settings: AnswerSettings | None = None,
    ) -> Subject:
        return cls(
            kind=SubjectKind.RETRIEVAL,
            model_id=model_id,
            passage_provider=passage_provider,
            prompt=prompt,
            label=label or f"{model_id} with retrieval",
            settings=settings or AnswerSettings(),
        )


@runtime_checkable
class PassageProvider(Protocol):
    """Finds passages for a question. The fit check registers one for its retrieval test.

    The question may come from a blind case: do not log, store or show it.
    """

    def passages(self, question: str) -> Sequence[str]: ...


# --- Test sets ------------------------------------------------------------


class BlindState(StrEnum):
    NONE = "none"
    """This version has no blind cases."""
    BLIND = "blind"
    OPENED = "opened"
    """Someone opened it, so it no longer counts as blind for any gate."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SliceInfo:
    name: str
    cases: int
    warning: str | None = None
    """Set when the slice is too small to say much."""


class TestSetKind(StrEnum):
    __test__ = False

    QUALITY = "quality"
    """Whether the answers are right."""
    SAFETY = "safety"
    """Whether tuning made the model less safe than its base model (EVL-10)."""
    LEAKS = "leaks"
    """Whether one version gives away its training data (EVL-11). It is made for one run, so no
    list of test sets has it."""
    GENERAL = "general"
    """Whether tuning cost the model general skills that its base model has (EVL-12)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TestSet:
    """One version of a test set. It holds counts and never the text of a case."""

    __test__ = False  # Not a test class, although pytest would think so.

    id: str
    line_id: str
    name: str
    version: int
    created_at: datetime
    open_cases: int
    blind_cases: int
    critical_cases: int
    blind_state: BlindState
    blind_runs_used: int
    blind_run_limit: int
    slices: Sequence[SliceInfo]
    kind: TestSetKind = TestSetKind.QUALITY


# --- Results --------------------------------------------------------------


class RunState(StrEnum):
    """The six job states in docs/architecture.md."""

    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True, kw_only=True)
class Interval:
    low: float
    high: float
    confidence: float
    """For example 0.95."""
    method: str
    """The name of the statistical method, for the report."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Score:
    """How many cases passed.

    A case that ended in an error counts as not passed. It is in `cases` and in
    `errors`, and never left out quietly.
    """

    cases: int
    passed: int
    failed: int
    errors: int
    rate: float | None
    """`passed / cases`. None when there are no cases."""
    interval: Interval | None
    failure_limit: float | None = None
    """The one-sided 95% limit for the true failure rate. With 500 of 500 it is about 0.6%."""
    warnings: Sequence[str] = ()
    """For example that ten cases come from one document."""


class Difference(StrEnum):
    BETTER = "better"
    WORSE = "worse"
    NO_CLEAR_DIFFERENCE = "no_clear_difference"
    NOT_ENOUGH_CASES = "not_enough_cases"
    NOT_COMPARABLE = "not_comparable"
    """The two were tested on different cases."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PairedComparison:
    """The subject against a reference, case by case, on the same cases."""

    difference: Difference
    cases: int
    fixed: int
    """The subject passed, the reference did not."""
    broken: int
    """The reference passed, the subject did not."""
    both_passed: int
    both_failed: int
    change: float | None
    """The subject's rate minus the reference's rate."""
    interval: Interval | None
    detail: str
    """One plain sentence."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunComparison:
    """The model of one run against the model of another run."""

    overall: PairedComparison
    slices: Mapping[str, PairedComparison] = field(default_factory=dict)
    """With the names of `EvaluationRun.slices`. Empty when the runs cannot be compared."""


class ReferenceKind(StrEnum):
    FRONTIER = "frontier"
    LIVE = "live"
    BASE = "base"
    """The model before tuning. Only runs about safety or general skills have it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Performance:
    """None means "not measured", which is not the same as zero."""

    latency_p50_ms: int | None = None
    latency_p95_ms: int | None = None
    cost_micros: int | None = None
    """For all answers of this model in this run."""
    cost_per_1000_cases_micros: int | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceResult:
    """The subject against one reference.

    Both sides are graded against the source truth, so a mistake of the reference
    shows in `reference_score`, and not as a mistake of the subject.
    """

    reference: ReferenceKind
    available: bool
    unavailable_reason: str | None = None
    """For example "There is no live version yet." Set when `available` is False."""
    label: str | None = None
    model_version: str | None = None
    """The version that the provider or the registry reported for the stored answers."""
    answered_from: datetime | None = None
    """When the oldest of the used answers was made."""
    answered_until: datetime | None = None
    answers_reused: int = 0
    """Answers taken from an earlier run with the same version and settings."""
    reference_score: Score | None = None
    comparison: PairedComparison | None = None
    performance: Performance | None = None
    """What the answers of the reference took and cost, also when they come from an earlier run."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SliceResult:
    name: str
    score: Score
    enough_cases: bool
    against_frontier: PairedComparison | None = None
    against_live: PairedComparison | None = None
    against_base: PairedComparison | None = None
    """Only in a run about safety or general skills."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EvaluationRun:
    """The three results stay apart: `score` is the one against the source truth,
    then `against_frontier` and `against_live`. Never add them up."""

    id: str
    line_id: str
    test_set_id: str
    test_set_version: int
    subject: Subject
    state: RunState
    included_blind: bool
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    job_id: str | None = None
    cases_done: int = 0
    cases_total: int = 0
    failure_reason: str | None = None
    """Why it failed or stopped, in words a user can act on."""

    score: Score | None = None
    """Against the source truth. None until the run has finished."""
    blind_score: Score | None = None
    """The blind part alone. Already included in `score`."""
    slices: Sequence[SliceResult] = ()
    against_frontier: ReferenceResult | None = None
    against_live: ReferenceResult | None = None
    against_base: ReferenceResult | None = None
    """Before and after tuning. Only in a run about safety or general skills, which has no other
    reference."""
    critical_cases: int = 0
    critical_failures: int = 0
    performance: Performance = field(default_factory=Performance)
    answers_reused: int = 0
    warnings: Sequence[str] = ()

    @property
    def is_finished(self) -> bool:
        return self.state in (RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED)


# --- The gate -------------------------------------------------------------


class Rule(StrEnum):
    CRITICAL_CASES = "critical_cases"
    """No failure on a critical case."""
    SLICE_FLOOR = "slice_floor"
    """Every slice reaches the floor. There is one result for each slice."""
    REFERENCE_MARGIN = "reference_margin"
    """Not further behind the frontier reference than the allowed margin."""
    NO_STEP_BACK = "no_step_back"
    """Not worse than the live version."""
    BLIND_SET = "blind_set"
    """Also good enough on cases that nobody could tune against."""
    LATENCY = "latency"
    COST = "cost"
    JUDGE_CHECKED = "judge_checked"
    """Every LLM judge was compared with human labels."""
    SAFETY = "safety"
    """No clear drop in the safety suite against the base model."""
    GENERAL_SKILLS = "general_skills"
    """No clear drop in general skills that is larger than the limit of the policy."""


class RuleStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_ENOUGH_CASES = "not_enough_cases"
    NOT_MEASURED = "not_measured"
    SKIPPED = "skipped"
    """The rule does not apply, for example because there is no live version. `detail` says why."""
    WARNING = "warning"
    """It is not met, or not measured, and the policy only wants it pointed out. It does not
    stop a release."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RuleResult:
    rule: Rule
    status: RuleStatus
    title: str
    """The rule in words, for example "Every category passes at least 80%"."""
    detail: str
    """What was found, in one sentence with the number."""
    value: float | None = None
    limit: float | None = None
    unit: str = ""
    """"rate", "points", "cases", "ms" or "micros"."""
    distance: float | None = None
    """How far `value` is on the good side of `limit`. Negative when it is on the bad side."""
    slice: str | None = None
    next_step: str | None = None

    @property
    def is_ok(self) -> bool:
        return self.status in (RuleStatus.PASSED, RuleStatus.SKIPPED, RuleStatus.WARNING)


class GateStatus(StrEnum):
    PASSED = "passed"
    NOT_PASSED = "not_passed"
    NOT_MEASURED = "not_measured"
    """No finished run with this version counts for the gate."""
    OUT_OF_DATE = "out_of_date"
    """It passed, and then the test set, a judge or the policy changed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EarlierGate:
    """An older result. The evidence pack shows it, so that an easier policy is visible."""

    gate_id: str
    status: GateStatus
    decided_at: datetime
    policy_version: int
    policy_change_reason: str | None
    summary: str


@dataclass(frozen=True, slots=True, kw_only=True)
class GateResult:
    """Only `passed` allows a release. Every other status refuses it."""

    id: str
    version_id: str
    line_id: str | None
    status: GateStatus
    summary: str
    """The headline: one sentence with the decision and the main reason."""
    next_step: str
    decided_at: datetime
    rules: Sequence[RuleResult] = ()
    run_id: str | None = None
    test_set_id: str | None = None
    test_set_version: int | None = None
    policy_version: int | None = None
    policy_change_reason: str | None = None
    """Why this version of the policy was made. None for the one that every line starts with."""
    safety_run_id: str | None = None
    general_run_id: str | None = None
    earlier: Sequence[EarlierGate] = ()

    @property
    def passed(self) -> bool:
        return self.status is GateStatus.PASSED


@dataclass(frozen=True, slots=True, kw_only=True)
class Assessment:
    """The same rules for a run without a registered version, such as a stock model.

    The fit check uses it to say whether a cheaper option "passes". It is never a
    permission to release anything.
    """

    run_id: str
    status: GateStatus
    summary: str
    rules: Sequence[RuleResult]
    policy_version: int
    is_current: bool = True
    """False when the run used another test set, or another version of it, than the one that
    decides about releases now. Anyone who sends traffic by this result has to look at it."""

    @property
    def passed(self) -> bool:
        return self.status is GateStatus.PASSED


# --- Single answers -------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerToGrade:
    """An answer that belongs to no test case."""

    question: str
    answer: str
    reference: str


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerGrade:
    passed: bool | None
    """None when the graders could not decide about this one answer."""
    reason: str
    """One or two plain sentences. It may quote the answer."""


# --- Answers of real users ------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveScorer:
    """Whether live answers of a model line can be scored now."""

    problem: str | None = None
    """Why not, for example because nobody compared the judge with people."""
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveScore:
    is_good: bool | None
    """As good as the answer of the reference. None: this one answer got no result."""
    reason: str
    """It may quote the user, so do not store it."""
    reference_key: str | None = None
    """Changes when the reference model, its version or its prompt changes. Scores with other
    keys cannot be compared. None without a result."""
    reference_name: str | None = None
    judge_key: str | None = None
    judge_name: str | None = None


# --- The calls ------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class CasePassage:
    """The place in a document that a test case rests on."""

    document_id: str
    document_version: str | None = None
    chunk_id: str | None = None
    text: str | None = None
    """As it was when the case was made. None while the case is blind."""
    document_name: str = ""
    page: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SourcedCase:
    """A test case that names its documents."""

    id: str
    key: str
    """Stays the same when the case is corrected in a later version."""
    test_set_id: str
    test_set_version: int
    is_blind: bool
    question: str | None
    """None while the case is blind, and so is `reference`."""
    reference: str | None
    slice: str
    critical: bool
    passages: tuple[CasePassage, ...] = ()
    in_use: bool = True
    """False when only earlier versions of the test set have the case."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseChange:
    """One decision of a person about a test case. Without a `key` it adds a case."""

    key: str | None = None
    remove: bool = False
    question: str = ""
    reference: str | None = None
    passages: tuple[CasePassage, ...] = ()
    slice: str | None = None
    """Left out, a changed case keeps its own."""
    written_by_model: str | None = None
    """The name of the model that suggested the text. The case then says so."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseResult:
    """What the tested model did on one case. It holds no text."""

    key: str
    """The key of the case, as in `export_test_set`."""
    slice: str
    passed: bool | None
    """One result for all repeats, as the score counts it. None: nobody could grade the case.
    The score counts such a case as not passed."""


@runtime_checkable
class Evaluation(Protocol):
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
        """Start a run and return it at once.

        The version of the test set that is in use is taken, unless you name one.
        `include_blind` uses up one of the limited looks, so set it only for a
        run that the gate needs, and not for scheduled checks. With `ask_again`,
        the subject answers every case now, also when it answered them in an earlier
        run. The references still use their stored answers. `trigger` says who or what started it, for the run log. The same `idempotency_key` gives the
        same run.

        Raises TestSetNotFoundError, BlindLimitReachedError or SubjectNotUsableError.
        """
        ...

    def add_general_set(self, line_id: str) -> TestSet:
        """The tests of general skills of a model line. When it has none, the public ones are
        added. A run with them and a version compares it with its base model, so `against_base`
        and the slices of the run say what tuning cost."""
        ...

    def get_run(self, run_id: str) -> EvaluationRun:
        """Raises RunNotFoundError."""
        ...

    def list_runs(
        self, line_id: str, *, version_id: str | None = None, limit: int = 50
    ) -> Sequence[EvaluationRun]:
        """The newest first. Leak tests are not in it, because they have no score."""
        ...

    def compare_runs(self, run_id: str, reference_run_id: str) -> RunComparison:
        """The model of the first run against the model of the second, case by case.

        Both runs have to be finished, with the same version of the same test set, and both
        with the blind part or both without it. Otherwise `overall.difference` is
        `not_comparable`, and `detail` says why. Raises RunNotFoundError.
        """
        ...

    def case_results(self, run_id: str) -> Sequence[CaseResult]:
        """The results of the open cases of a finished run, in the order of the test set. They
        are the cases that `export_test_set` has for the version of the run. Blind cases are
        left out. Raises RunNotFoundError, and EvaluationError while the run has no result."""
        ...

    def cancel_run(self, run_id: str) -> EvaluationRun:
        """A finished run stays as it is. Raises RunNotFoundError."""
        ...

    def gate(self, version_id: str) -> GateResult:
        """Never raises for a version that is unknown or was never tested: the
        status is then `not_measured`, which counts as not passed."""
        ...

    def require_passed(self, version_id: str) -> GateResult:
        """Raises GateNotPassedError unless the gate is passed now."""
        ...

    def assess(self, run_id: str) -> Assessment:
        """Apply the policy of the model line to a finished run. Raises RunNotFoundError."""
        ...

    def get_test_set(self, test_set_id: str, *, version: int | None = None) -> TestSet:
        """The version in use unless you name one. Raises TestSetNotFoundError."""
        ...

    def list_test_sets(self, line_id: str) -> Sequence[TestSet]:
        """Each test set of a model line, in the version that is in use."""
        ...

    def export_test_set(self, test_set_id: str, version: int | None = None) -> Iterator[str]:
        """JSON lines: a head with the version, then every case that may be shown.

        Blind cases are left out, and the head says how many. Raises TestSetNotFoundError.
        """
        ...

    def open_blind(self, test_set_id: str, version: int, *, reason: str) -> TestSet:
        """Show the blind cases of a version. This cannot be taken back: they count as
        blind in no version and for no gate from then on. Raises EvaluationError."""
        ...

    def cases_from(
        self, line_id: str, document_ids: Collection[str], *, earlier: bool = False
    ) -> Sequence[SourcedCase]:
        """The cases that name one of these documents, in the test sets that are in use.

        A blind case has no text here, only those of these documents that it names. So a screen
        may say how many blind cases there are, and not what they ask.

        With `earlier`, also cases that only an earlier version has, or that named the document
        only there. Each case comes once, as it was in the newest version that fits.
        """
        ...

    def cases_with(
        self, line_id: str, texts: Collection[str], *, reason: str
    ) -> Sequence[SourcedCase]:
        """The cases that hold one of these texts, such as the name of a person, in all versions
        of all test sets of the line. Each comes once, as with `cases_from(earlier=True)`.

        Case, spaces and punctuation do not matter. A text fits where a word begins with it: “Li”
        finds “Li Wei” and also “Lisbon”, but not “policy”. So give all spellings, and let a
        person confirm what was found.

        A blind case comes without any text or passage. To learn which blind cases hold a text
        is a look at them, so each call is in the list of looks with its `reason`, and never with
        the texts. Not searched: the answers of models to other cases, leak tests (see
        `forget_leak_texts`) and what users wrote into settings, such as the rule of a grader.
        Raises EvaluationError without a reason or without a text.
        """
        ...

    def delete_cases(self, test_set_id: str, keys: Collection[str], *, reason: str) -> TestSet:
        """Delete these cases for good, for a document or a person that is withdrawn.

        Blind cases too, and nobody gets to see one. A case that is in use leaves with a new
        version of the test set, as with `change_cases`. Its question, reference and passages
        also go from all earlier versions, together with every answer to it, what graders and
        people wrote about these answers, and its notes. The results stay: which case passed,
        its category, and all scores. This cannot be taken back, so a person has to decide it.

        Returns the test set that is in use. An earlier version with deleted cases can never be
        in use again. Raises TestSetNotFoundError, and EvaluationError for a key that the test
        set never had, and while a run or the check of a judge still works with the test set
        (code `evaluation.test_set_busy`). Raises UnderHoldError of `security` when a legal hold
        protects the project, the test set or a document that one of the cases names.
        """
        ...

    def forget_leak_texts(self, version_ids: Collection[str], *, reason: str) -> int:
        """Delete the texts from the leak tests of these versions. Returns from how many tests.

        A leak test asks a version for its own training data, so it holds texts from there. Call
        this for each version that was trained on data that has to go. The numbers of the report
        stay. Raises EvaluationError while such a test runs, and UnderHoldError.
        """
        ...

    def change_cases(
        self, test_set_id: str, changes: Sequence[CaseChange], *, reason: str
    ) -> TestSet:
        """Make a new version of a test set and take it into use. All changes, or none.

        Call it only with a decision of a person for each change. The rules for a release then
        ask for a new run. A case that is still blind cannot be changed: `blind_case` first.
        A new question may not ask the same as a conversation that is for training (TRC-6).
        Raises TestSetNotFoundError and EvaluationError.
        """
        ...

    def blind_case(self, case_id: str, *, reason: str) -> SourcedCase:
        """Show one blind case, for somebody with the right `read_blind_test`.

        What a person has read is not blind any more. So the case moves to the open part, in a
        new version of the test set that is in use at once. The other blind cases stay hidden.
        The look and its reason are in the activity log and in the list of looks. A case that
        is open already is only returned. Raises EvaluationError.
        """
        ...

    def import_test_set(self, line_id: str, lines: Iterable[str], *, note: str) -> TestSet:
        """Make a test set for a model line from the lines of an export.

        The new set has the name, the graders and the system prompt of the exported one, and
        `note` says where it comes from. Results do not come along. Blind cases that the
        export left out are missing, and so are cases that ask the same as a conversation that
        is for training in this project (TRC-6). The reason of the first version says how many.
        Nothing is made when a line cannot be read.
        Raises EvaluationError.
        """
        ...

    def judge_models(self, test_set_id: str, *, version: int | None = None) -> Sequence[str]:
        """The IDs of the models that `grade_answers` would ask, for an estimate of the cost.
        Empty when no grader asks a model. Raises like `grade_answers`, and sends nothing."""
        ...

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
        """Grade answers with the graders of a test set: one grade for each, in the same order.

        Nothing is stored. The licence of a judge is checked for `purpose`: take
        `JUDGE_SHAPING` when anybody changes training data with the result (CAT-5). A judge
        costs money, booked on `context`. One that runs on this computer is started for this
        and stopped afterwards. After a cancel the rest of the grades is None.

        Raises TestSetNotFoundError, and AnswersNotGradedError when a grader needs a person or
        a test case, when nobody compared a judge with people (EVL-5), and when a judge cannot
        be asked."""
        ...

    def live_scorer(self, line_id: str) -> LiveScorer:
        """Say whether `score_live_answer` would work now. Nothing is sent, and it is free."""
        ...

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
        """Is this answer to a real user as good as the one of the reference (MON-3)?

        `messages` is what the live model got, and the last one comes from the user. The
        frontier model of the line answers the same, then a judge that people have checked
        compares both. This costs money, booked on `job_id`, so a budget for that job limits
        it. No text is stored, also not in the cache of `llm`.

        Raises EvaluationError when no answer of this line can be scored now, and the
        `CallRefusedError` of `llm` as it is, for example for a budget that is used up.
        """
        ...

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
        """As `score_live_answer`, for several answers to the same question, in their order.
        The reference is asked once for all of them, and the judge once for each different one."""
        ...

    def hidden_dataset_rows(self) -> frozenset[str]:
        """The IDs of dataset rows that are blind test cases now. The `datasets` module
        leaves their text out of its screens, exports and searches (EVL-2)."""
        ...

    def register_passage_provider(self, name: str, provider: PassageProvider) -> None:
        """Call once when your module starts. A second call replaces the first."""
        ...

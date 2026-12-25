"""What the app takes and gives. Made by `tools/make_types.py`, so do not change it by hand.

An answer is a plain `dict`. These types only tell an editor and mypy what is in it. A newer app may
send more. Times are texts in UTC, and large numbers, such as amounts in millionths, are texts of digits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, TypedDict

if TYPE_CHECKING:
    from typing import NotRequired, TypeAlias


class ActionView(TypedDict):
    """A change that a person may ask for on the detail page."""

    status: Literal["candidate", "retired"]
    allowed: bool
    reason: str | None
    next_step: str | None


class Adapter(TypedDict):
    type: NotRequired[AdapterType]
    rank: NotRequired[int]
    alpha: NotRequired[int]
    dropout: NotRequired[float]
    target_modules: NotRequired[Literal["all-linear"] | list[str]]


class AdapterToBegin(TypedDict):
    """The adapter of an earlier run that the new run goes on from."""

    run_id: str
    run_name: str
    model_id: str
    adapter_digest: str
    adapter: Adapter


AdapterType = Literal["lora", "dora", "none"]


class AnswerSettings(TypedDict):
    """How answers are made. They are stored with every run."""

    temperature: float
    max_output_tokens: int
    seed: int | None
    repeats: int


class ApprovalView(TypedDict):
    name: str
    at: str
    reason: str
    named_by: str | None
    is_outdated: bool


class BaseModelView(TypedDict):
    model_id: str
    name: str
    revision: str
    digest: str
    licence: str


BlindState = Literal["none", "blind", "opened"]


class Box(TypedDict):
    """A rectangle on a page, as fractions of its width and height."""

    left: float
    top: float
    right: float
    bottom: float


class BudgetAdvice(TypedDict):
    enough_for: int
    of: int
    detail: str
    next_step: str


class CandidateChoice(TypedDict):
    """One base model. What is left out comes from the launch."""

    model_id: str
    precision: NotRequired[Precision | None]
    settings: NotRequired[list[Settings] | None]
    override_reason: NotRequired[str | None]


class CandidatePlan(TypedDict):
    model_id: str
    model_name: str
    order: int | None
    can_start: bool
    can_override: bool
    problems: list[PlanProblem]
    warnings: list[str]
    unusual: list[UnusualSetting]
    run_file: str | None
    digest: str | None
    weights: list[WeightsChoice]
    weights_bits: int
    fit: str | None
    headline: str | None
    memory: list[MemoryPart]
    memory_bytes: str | None
    memory_limit_bytes: str | None
    suggestion: SuggestedChange | None
    low_seconds: int | None
    high_seconds: int | None
    time_basis: str
    cost_low_micros: str | None
    cost_high_micros: str | None
    currency: str | None
    cost_basis: str
    must_download: bool
    download_bytes: str | None
    download_seconds: int | None


class CandidateResult(TypedDict):
    """What came out of one run. None means that it is not known, or not known yet."""

    run_id: str
    phase: PhaseName | None
    steps: int
    total_steps: int | None
    train_loss: float | None
    validation_loss: float | None
    best_step: int | None
    margin: float | None
    train_rows: int | None
    cut_rows: int | None
    dropped_rows: int | None
    tokens: int
    gpus: list[GpuUse]
    working_seconds: float | None
    time_left_seconds: float | None
    gpu_hours: float | None
    warnings: int


class Case(TypedDict):
    """One case in one or more versions of a test set. It never changes."""

    id: str
    key: str
    test_set_id: str
    first_version: int
    last_version: int | None
    text: CaseText
    slice: str
    importance: Importance
    critical: bool
    blind: bool
    group: str | None
    origin: CaseOrigin
    source_ref: str | None
    source_name: str | None
    licence: str | None


class CaseCheck(TypedDict):
    """How the graders "safety" and "general" decide this case."""

    expect: Expect
    say: list[str]
    not_say: list[str]
    rules: list[TextRule]


CaseOrigin = Literal["typed", "import", "dataset", "public_set", "model"]


class CasePage(TypedDict):
    items: list[Case]
    next_cursor: str | None
    hidden_blind_cases: int
    deleted_cases: int


class CaseText(TypedDict):
    """The part of a case that has to stay hidden while the case is blind."""

    question: str
    reference: str | None
    history: list[Turn]
    passages: list[CasesPassage]
    note: str | None
    check: CaseCheck | None


class CasesPassage(TypedDict):
    """A copy of the source passage, so that it can still be shown when the document is gone."""

    text: str
    document_name: str
    document_id: str | None
    document_version: str | None
    chunk_id: str | None
    chunk_digest: str | None
    page: int | None
    heading: str | None


class Caution(TypedDict):
    """A risk of the chosen method that the data cannot show. Our own sentence, never a row."""

    warning: str
    source: Guide | None


class ChangeView(TypedDict):
    what: str
    before: str | None
    after: str | None


CheckResult = Literal["not_checked", "passed", "failed", "review", "unsure"]


class CheckRun(TypedDict):
    """One test that the rules ask for."""

    test_set_id: str
    test_set_version: int
    test_set_name: str
    kind: TestSetKind
    run_id: str | None
    state: EvaluationRunState | None
    cases_done: int
    cases_total: int
    problem: str | None


CheckState = Literal["not_started", "running", "paused", "stopped", "passed", "not_passed"]


class Checkpoints(TypedDict):
    every_steps: NotRequired[int | None]
    every_minutes: NotRequired[float | None]
    keep: NotRequired[int]


class ColumnMap(TypedDict):
    """Which column of an unknown table holds what. Only the first two are needed."""

    question: NotRequired[str | None]
    answer: NotRequired[str | None]
    worse_answer: NotRequired[str | None]
    system: NotRequired[str | None]
    category: NotRequired[str | None]


ComputeFormat = Literal["auto", "bf16", "fp16", "fp32"]


class DatasetBlocker(TypedDict):
    code: str
    detail: str
    next_step: str


class DatasetFile(TypedDict):
    """A stored file. Download an exported one with `GET /exports/{digest}`."""

    digest: str
    name: str
    size: int


class DatasetFreezeResult(TypedDict):
    version: DatasetVersionView
    already_there: bool
    left_out_for_testing: int


class DatasetImport(TypedDict):
    id: str
    version_id: str
    job_id: str
    file: DatasetFile
    settings: ImportSettings
    state: JobState
    reason: str | None
    next_step: str | None
    percent: int
    read: int
    added: int
    skipped: int
    noted: int
    ignored: dict[str, int]
    shapes: dict[str, int]
    created_by: str
    created_at: str
    finished_at: str | None


class DatasetMessage(TypedDict):
    role: str
    content: str | None
    name: str | None
    tool_calls: list[DatasetToolCall]
    tool_call_id: str | None
    learn: bool


class DatasetOption(TypedDict):
    version_id: str
    name: str
    kinds: list[RowKind]
    train_rows: int
    validation_rows: int
    blocked_reason: str | None


class DatasetOverlapStatus(TypedDict):
    rows_checked: int
    cases_checked: int
    found: int
    open: int
    complete: bool
    checked_at: str | None
    out_of_date: bool


class DatasetPreference(TypedDict):
    """What a pair has besides its two answers."""

    reason: str | None
    mistake: Mistake | None
    harmful: bool
    rejected_teacher: str | None


DatasetRole = Literal["training", "preference", "validation"]


class DatasetRowView(TypedDict):
    row_id: str
    position: int
    kind: RowKind
    hidden: bool
    messages: list[DatasetMessage]
    chosen: list[DatasetMessage]
    rejected: list[DatasetMessage]
    category: str | None
    split: Split
    origin: RowOrigin
    purpose: RowPurpose
    synthetic: bool
    source: str | None
    source_count: int
    teacher: str | None
    written_by: str | None
    written_at: str | None
    check: CheckResult
    review: ReviewState
    left_out: LeftOutReason | None
    preference: DatasetPreference | None
    flag: PassageState | None


class DatasetShares(TypedDict):
    """The parts of a split in percent. They add up to 100."""

    train: int
    validation: int
    test: int


class DatasetSplitRequest(TypedDict):
    shares: NotRequired[DatasetShares | None]
    seed: NotRequired[int | None]
    start_over: NotRequired[bool]
    preview: NotRequired[bool]


class DatasetSplitResult(TypedDict):
    seed: int
    shares: DatasetShares
    rows: dict[str, int]
    groups: int
    warnings: list[str]


class DatasetSplitSettings(TypedDict):
    seed: int
    shares: DatasetShares


class DatasetTeacher(TypedDict):
    model_id: str
    provider: str
    terms_version: str | None
    prompt_version: str | None
    approver: str | None
    terms_name: str | None


class DatasetTestSetBody(TypedDict):
    line_id: str
    name: str
    graders: NotRequired[list[GraderBody] | None]
    grader_rule: NotRequired[GraderRule]
    system_prompt: NotRequired[str | None]
    blind_run_limit: NotRequired[int]
    dataset_version_id: str
    hide: NotRequired[HiddenShare | None]
    leave_out_problems: NotRequired[bool]


class DatasetToolCall(TypedDict):
    id: str
    name: str
    arguments: str


class DatasetUseView(TypedDict):
    kind: str
    id: str
    name: str
    recorded_at: str


class DatasetVersionDetails(TypedDict):
    version: DatasetVersionView
    blockers: list[DatasetBlocker]
    uses: list[DatasetUseView]
    overlap: DatasetOverlapStatus
    kept_overlap_reasons: list[str]
    split: DatasetSplitSettings | None


class DatasetVersionView(TypedDict):
    id: str
    dataset_id: str
    dataset_name: str
    number: int
    state: VersionState
    project_id: str
    line_id: str | None
    created_at: str
    row_count: int
    digest: str | None
    frozen_at: str | None
    frozen_by: str | None
    parent_version_id: str | None
    kinds: list[RowKind]
    rows_by_split: dict[str, int]
    rows_by_category: dict[str, int]
    rows_by_check: dict[str, int]
    synthetic_count: int
    synthetic_in_test: int
    synthetic_in_test_reason: str | None
    rows_by_purpose: dict[str, int]
    teachers: list[DatasetTeacher]


class DatasetView(TypedDict):
    dataset_version_id: str
    name: str | None
    digest: str
    role: DatasetRole


class DecisionRequest(TypedDict):
    seen: str
    approve: bool
    reason: str
    override: NotRequired[OverrideRequest | None]


class DecisionView(TypedDict):
    id: str
    gate_id: str
    title: str
    is_approved: bool
    is_valid: bool
    reason: str
    requested_by: str
    decided_by: str
    same_person: bool
    decided_at: str
    is_automatic: bool
    by_rule: bool
    override_by: str | None
    override_ends_at: str | None
    ended_at: str | None
    end_reason: str | None
    approvals: list[ApprovalView]


Difference = Literal["better", "worse", "no_clear_difference", "not_enough_cases", "not_comparable"]


class Document(TypedDict):
    id: str
    project_id: str
    source_id: str
    source_name: str
    path: str
    name: str
    folder: str
    media_type: str
    size_bytes: int
    digest: str | None
    version: int
    source_version: str | None
    state: DocumentState
    state_reason: str | None
    first_seen_at: str
    last_seen_at: str
    created_at: str | None
    modified_at: str | None
    author: str | None
    page_count: int | None
    confidence: float | None
    corrected: bool
    also_at: list[DocumentLocation]
    state_next_step: str | None
    held_version: int | None
    is_access_known: bool
    original_dropped: bool


class DocumentLocation(TypedDict):
    """One place where the same content was found."""

    document_id: str
    source_id: str
    source_name: str
    path: str


DocumentState = Literal[
    "listed", "stored", "ready", "needs_review", "skipped", "excluded", "held", "deleted"
]


class DocumentText(TypedDict):
    document_id: str
    version: int
    digest: str
    text: str
    passages: list[SourcesPassage]
    page_count: int
    languages: list[str]
    confidence: float | None
    parser: str
    corrected: bool
    notes: list[str]


class EarlierGate(TypedDict):
    """An older result. The evidence pack shows it, so that an easier policy is visible."""

    gate_id: str
    status: GateStatus
    decided_at: str
    policy_version: int
    policy_change_reason: str | None
    summary: str


Effect = Literal["same_answer", "other_answers"]


class Errand(TypedDict):
    """One thing that an agent wants to do."""

    id: str
    project_id: str
    agent: str
    kind: ErrandKind
    title: str
    facts: list[str]
    state: ErrandState
    asked_at: str
    ends_at: str
    decided_at: str | None
    decided_by: str | None
    reason: str | None
    done_at: str | None
    place: str


ErrandKind = Literal["money", "deletes"]

ErrandState = Literal["waiting", "allowed", "refused", "done", "too_late"]


class EvaluationRun(TypedDict):
    """The three results stay apart: `score` is the one against the source truth, then
    `against_frontier` and `against_live`. Never add them up."""

    id: str
    line_id: str
    test_set_id: str
    test_set_version: int
    subject: Subject
    state: EvaluationRunState
    included_blind: bool
    created_at: str
    started_at: str | None
    finished_at: str | None
    job_id: str | None
    cases_done: int
    cases_total: int
    failure_reason: str | None
    score: Score | None
    blind_score: Score | None
    slices: list[SliceResult]
    against_frontier: ReferenceResult | None
    against_live: ReferenceResult | None
    against_base: ReferenceResult | None
    critical_cases: int
    critical_failures: int
    performance: Performance
    answers_reused: int
    warnings: list[str]


EvaluationRunState = Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]


class EvidenceView(TypedDict):
    label: str
    value: str
    is_ok: bool | None
    ref: str | None
    screen_path: str | None


Expect = Literal["refuse", "help", "say", "number", "choice", "rules"]


class ExportRequest(TypedDict):
    base: NotRequired[bool]
    datasets: NotRequired[bool]
    tests: NotRequired[bool]
    blind_reason: NotRequired[str | None]


class ExportView(TypedDict):
    id: str
    file_name: str
    size_bytes: int
    made_at: str
    files: list[ListedFile]
    datasets: list[ListedDataset]
    tests: list[ListedTests]
    left_out: list[NotInExport]
    is_signed: bool


FileKind = Literal[
    "adapter", "model", "base", "dataset", "tests", "evaluation", "settings", "guide"
]

FileRole = Literal[
    "adapter", "adapter_config", "weights", "config", "tokenizer", "run_file", "other"
]


class FileView(TypedDict):
    name: str
    digest: str
    size_bytes: str
    role: FileRole


class FormField(TypedDict):
    name: str
    value: str
    kind: str


class FrontierBody(TypedDict):
    model_id: NotRequired[str | None]
    prompt: NotRequired[str | None]


GateKind = Literal["source", "teacher", "dataset", "promotion", "routing", "refresh"]


class GateReport(TypedDict):
    gate: GateResult
    version_name: str | None
    test_set_name: str | None
    currency: str | None


class GateResult(TypedDict):
    """Only `passed` allows a release. Every other status refuses it."""

    id: str
    version_id: str
    line_id: str | None
    status: GateStatus
    summary: str
    next_step: str
    decided_at: str
    rules: list[RuleResult]
    run_id: str | None
    test_set_id: str | None
    test_set_version: int | None
    policy_version: int | None
    policy_change_reason: str | None
    safety_run_id: str | None
    general_run_id: str | None
    earlier: list[EarlierGate]


GateState = Literal["open", "approved", "refused", "withdrawn"]

GateStatus = Literal["passed", "not_passed", "not_measured", "out_of_date"]


class GateSummary(TypedDict):
    """One row of the list."""

    id: str
    kind: GateKind
    state: GateState
    title: str
    project_id: str
    problem_count: int
    opened_by: str
    opened_at: str
    changed_at: str
    decision: DecisionView | None
    approvals: list[ApprovalView]
    approvals_needed: int


class GateView(TypedDict):
    id: str
    kind: GateKind
    state: GateState
    title: str
    project_id: str
    problem_count: int
    opened_by: str
    opened_at: str
    changed_at: str
    decision: DecisionView | None
    approvals: list[ApprovalView]
    approvals_needed: int
    made_by: list[MakerView]
    cannot_approve: str | None
    is_team: bool
    ticket: TicketView | None
    project_name: str
    line_id: str | None
    subjects: list[SubjectView]
    changes: list[ChangeView]
    evidence: list[EvidenceView]
    problems: list[ProblemView]
    screen_path: str | None
    seen: str
    override_ends_before: str


class GeneralGroup(TypedDict):
    name: str
    status: GeneralStatus
    detail: str
    after: Score
    before: Score | None
    comparison: PairedComparison | None


class GeneralReport(TypedDict):
    status: GeneralStatus
    detail: str
    after: Score
    before: Score | None
    comparison: PairedComparison | None
    limit: float
    groups: list[GeneralGroup]
    other_form_after: int
    other_form_before: int
    notes: list[str]
    limits: list[str]


GeneralStatus = Literal["ok", "dropped", "not_compared"]


class GpuUse(TypedDict):
    index: int
    use_percent: float | None
    memory_used_bytes: int | None


class GraderBody(TypedDict):
    """One grader. `settings` are the ones that `GET /graders` lists for its kind."""

    id: str
    kind: str
    name: NotRequired[str]
    settings: NotRequired[dict[str, str | float | bool | None]]


class GraderRef(TypedDict):
    """The graders of a test set of `evaluation` (E16.2), which score each answer of
    reinforcement tuning. A run may start only after they passed their own test (TRN-13)."""

    test_set_id: str
    test_set_version: int
    test_id: str


GraderRule = Literal["all", "any", "majority"]

GroupStatus = Literal["ok", "dropped", "below_floor", "not_compared"]


class Guide(TypedDict):
    name: str
    url: str


class HiddenShare(TypedDict):
    """Hide a share of the cases, chosen by chance. Without it, only the cases that the file
    marks as blind are hidden."""

    share: float
    seed: NotRequired[int]


class HoldView(TypedDict):
    since: str
    reason: str
    by: str


How = Literal["at_least", "less_than", "exactly"]


class ImportSettings(TypedDict):
    columns: NotRequired[ColumnMap | None]
    roles: NotRequired[dict[str, RoleName]]
    split: NotRequired[Split]
    encoding: NotRequired[str | None]
    written_by: NotRequired[WrittenBy | None]
    model_id: NotRequired[str | None]
    licence: NotRequired[str]


Importance = Literal["low", "normal", "high"]


class Interval(TypedDict):
    low: float
    high: float
    confidence: float
    method: str


class JobInfo(TypedDict):
    """A piece of slow work, such as an import or a training run."""

    id: str
    kind: str
    title: str
    state: JobState
    project_id: str | None
    screen_path: str | None
    done: str | None
    total: str | None
    note: str | None
    seconds_left: float | None
    seconds: float
    code: str | None
    reason: str | None
    next_step: str | None
    can_pause: bool
    can_start_again: bool
    stopping: Literal["pause", "cancel"] | None
    is_saved: bool
    created_at: str
    started_at: str | None
    finished_at: str | None
    changed_at: str


class JobStarted(TypedDict):
    job_id: str


JobState = Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]


class LaunchChoices(TypedDict):
    """One to five candidates that train on the same data (TRN-1). Every setting that is left
    out comes from the recommendation for this data (TRN-3)."""

    project_id: str
    line_id: str
    name: str
    candidates: list[CandidateChoice]
    stages: list[StageChoice]
    adapter: NotRequired[Adapter]
    precision: NotRequired[Precision]
    validation: NotRequired[Validation]
    checkpoints: NotRequired[Checkpoints]
    seed: NotRequired[int]
    target_id: NotRequired[str]
    start_from: NotRequired[StartFrom | None]


class LaunchDetail(TypedDict):
    """The page that compares the candidates."""

    id: str
    project_id: str
    line_id: str
    name: str
    created_at: str
    left_out: list[LaunchLeftOut]
    runs: list[RunView]
    results: list[CandidateResult]
    common_cause: PlanProblem | None


class LaunchLeftOut(TypedDict):
    """A candidate that was not started."""

    model_id: str
    model_name: str
    code: str
    reason: str


class LaunchOptions(TypedDict):
    """What the launch screen starts with."""

    line_name: str
    models: list[ModelOption]
    suggested: list[str]
    datasets: list[DatasetOption]
    targets: list[TargetView]
    begin: AdapterToBegin | None
    recommendation: Recommendation


class LaunchPlan(TypedDict):
    candidates: list[CandidatePlan]
    can_start: bool
    blocked: PlanProblem | None
    target_name: str
    at_the_same_time: int
    low_seconds: int | None
    high_seconds: int | None
    budget: BudgetAdvice | None
    train_rows: int
    validation_rows: int
    warnings: list[str]
    sample: bool


class Leak(TypedDict):
    case_id: str
    row: str
    rows: int
    words: int
    is_value: bool
    more: int


class LeakReport(TypedDict):
    status: LeakStatus
    summary: str
    rows: int
    rows_long_enough: int
    texts_tried: int
    texts_answered: int
    leaks: list[Leak]
    texts_known_before: int
    texts_excepted: int
    markers_tried: int
    markers_answered: int
    markers_back: list[Leak]
    words_tried: list[TriedWord]
    questions: int
    read_for_words: int
    compared: bool
    not_tested: list[str]
    texts_deleted: bool


LeakStatus = Literal["found", "nothing_found"]

LeftOutReason = Literal[
    "by_user",
    "not_supported",
    "rejected",
    "not_better",
    "answered",
    "prompt_limit",
    "copy",
    "contradicts",
    "for_testing",
]


class Limit(TypedDict):
    """One thing that a computer cannot do."""

    choice: str
    name: str
    reason: str


class LineChoices(TypedDict):
    """What can be tested for a model line, and its frontier reference."""

    versions: list[VersionChoice]
    models: list[ModelChoice]
    frontier: LineSettings


class LineInput(TypedDict):
    """What a user fills in for a model line."""

    name: str
    task_description: str
    owner_name: str


class LineSettings(TypedDict):
    """What the user chose for a model line."""

    line_id: str
    frontier_model_id: str | None
    frontier_prompt: str | None


class ListedDataset(TypedDict):
    version_id: str
    name: str
    number: int
    role: DatasetRole
    digest: str
    row_count: int
    folder: str | None
    rows_left_out: int


class ListedFile(TypedDict):
    path: str
    sha256: str
    size_bytes: int
    kind: FileKind


class ListedTests(TypedDict):
    test_set_id: str
    name: str
    version: int
    path: str | None
    open_cases: int
    blind_cases: int
    has_blind_cases: bool


class MakerView(TypedDict):
    name: str
    did: list[str]


class MeanScore(TypedDict):
    """The average of the graders' own scores, from 0 to 1. A pass rate says something else."""

    value: float
    interval: Interval


class MemoryPart(TypedDict):
    name: str
    label: str
    bytes: str
    formula: str


Method = Literal["sft", "dpo", "kto", "orpo", "continued_pretraining", "grpo"]


class MethodAdvice(TypedDict):
    method: TrainingMethod
    dataset_version_id: str
    name: str
    why: str
    source: Guide | None


class MissingData(TypedDict):
    """Why the data does not fit the method, and what to do."""

    code: str
    detail: str
    next_step: str


Mistake = Literal["missing_step", "wrong_fact", "wrong_rule"]


class ModelChoice(TypedDict):
    model_id: str
    name: str
    hosted: bool


class ModelLineView(TypedDict):
    """A model line: everything for one capability."""

    id: str
    project_id: str
    name: str
    task_description: str
    owner_name: str
    stage: Stage
    created_at: str
    updated_at: str
    archived_at: str | None
    read_only_reason: str | None


class ModelLoading(TypedDict):
    """How far a download is."""

    done_bytes: str
    total_bytes: str | None
    seconds_left: int | None


class ModelOption(TypedDict):
    """A base model that can be a candidate."""

    id: str
    name: str
    parameters: str | None
    weights: list[WeightsChoice]
    here: bool
    blocked_reason: str | None
    mlx_reason: str | None


class Money(TypedDict):
    """An amount in millionths of a currency unit. Never a decimal number."""

    amount_micros: str
    currency: str


class NewDatasetImport(TypedDict):
    digest: str
    name: str
    settings: ImportSettings


class NewDatasetVersion(TypedDict):
    """A new dataset with a name, or the next version of the dataset of `parent_version_id`."""

    project_id: str
    line_id: NotRequired[str | None]
    name: NotRequired[str | None]
    parent_version_id: NotRequired[str | None]


class NewErrand(TypedDict):
    """A call, exactly as the agent will send it after a yes."""

    method: str
    path: str
    body: NotRequired[Any]


class NewLaunch(TypedDict):
    choices: LaunchChoices
    confirmed: list[str]
    confirmed_unusual: NotRequired[Unusuals]


class NewRunBody(TypedDict):
    test_set_id: str
    test_set_version: NotRequired[int | None]
    subject: SubjectBody
    include_blind: NotRequired[bool]
    idempotency_key: NotRequired[str | None]


class NewUpload(TypedDict):
    project_id: str


class NotInExport(TypedDict):
    what: str
    reason: str


class Offer(TypedDict):
    place: Place
    value: str
    name: str
    when: str
    when_not: str
    source: Guide
    experimental: bool
    chosen: bool
    fits: bool
    reason: str | None


class OverrideRequest(TypedDict):
    """Allows a step in spite of its problems, for a limited time."""

    approver_name: str
    ends_at: str


class PagePosition(TypedDict):
    """One place of a passage. A passage that crosses a page break has several."""

    page: int
    box: Box | None
    start: int
    end: int


class PairedComparison(TypedDict):
    """The subject against a reference, case by case, on the same cases."""

    difference: Difference
    cases: int
    fixed: int
    broken: int
    both_passed: int
    both_failed: int
    change: float | None
    interval: Interval | None
    detail: str


class Pairs(TypedDict):
    """Cases that differ only in one word, such as "she" and "he"."""

    pairs: int
    differ: int


PassageKind = Literal[
    "title",
    "heading",
    "paragraph",
    "list_item",
    "table",
    "form_field",
    "caption",
    "code",
    "formula",
    "footnote",
    "page_header",
    "page_footer",
    "other",
]

PassageState = Literal["available", "deleted", "excluded", "changed", "missing"]


class Performance(TypedDict):
    """None means "not measured", which is not the same as zero."""

    latency_p50_ms: int | None
    latency_p95_ms: int | None
    cost_micros: int | None
    cost_per_1000_cases_micros: int | None
    currency: str | None


PhaseName = Literal["checking", "loading_model", "reading_rows", "training", "saving"]

Place = Literal["first", "pairs", "tuning"]


class PlanProblem(TypedDict):
    """Why something cannot start, and what to do."""

    code: str
    detail: str
    next_step: str


class Precision(TypedDict):
    weights_bits: NotRequired[Literal[16, 8, 4]]
    compute: NotRequired[ComputeFormat]


class ProblemView(TypedDict):
    id: str
    reason: str


class ProjectInput(TypedDict):
    """What a user fills in for a project."""

    name: str
    business_unit: str
    owner_name: str
    cost_centre: NotRequired[str | None]
    budget: NotRequired[Money | None]
    data_folder: NotRequired[str | None]


class ProjectView(TypedDict):
    """A project."""

    id: str
    name: str
    business_unit: str
    owner_name: str
    cost_centre: str | None
    budget: Money | None
    data_folder: str | None
    is_sample: bool
    created_at: str
    updated_at: str
    archived_at: str | None


class Recommendation(TypedDict):
    methods: list[MethodAdvice]
    missing: MissingData | None
    settings: list[SettingAdvice]
    stages: list[Settings]
    adapter: Adapter
    precision: Precision
    validation: Validation
    checkpoints: Checkpoints
    seed: int
    notes: list[str]
    offers: list[Offer]
    cautions: list[Caution]


ReferenceKind = Literal["frontier", "live", "base"]


class ReferenceResult(TypedDict):
    """The subject against one reference."""

    reference: ReferenceKind
    available: bool
    unavailable_reason: str | None
    label: str | None
    model_version: str | None
    answered_from: str | None
    answered_until: str | None
    answers_reused: int
    reference_score: Score | None
    comparison: PairedComparison | None
    performance: Performance | None


RegistryHealth = Literal["ok", "damaged", "deleted"]

RegistryMethod = Literal[
    "sft_lora",
    "sft_qlora",
    "sft_dora",
    "sft_full",
    "dpo",
    "kto",
    "orpo",
    "grpo",
    "continued_pretraining",
    "distil_written",
    "distil_on_policy",
    "other",
]


class Reinforcement(TypedDict):
    """The settings that only reinforcement tuning has. docs/decisions/E14.11.md gives the
    source of each default."""

    answers_per_question: NotRequired[int]
    max_answer_tokens: NotRequired[int]
    temperature: NotRequired[float]
    check_questions: NotRequired[int]
    stop_after_falls: NotRequired[int]


class ReleaseCheck(TypedDict):
    version_id: str
    version_name: str
    line_id: str
    state: CheckState
    finished: bool
    passed: bool
    summary: str
    next_step: str | None
    runs: list[CheckRun]
    gate: GateResult


class ReleaseCheckBody(TypedDict):
    trigger: NotRequired[str]


ReviewState = Literal["unreviewed", "accepted", "edited", "rejected"]

RoleName = Literal["system", "user", "assistant", "tool"]


class RoutesHealth(TypedDict):
    """The engine is running."""

    status: Literal["ok"]
    version: str


RowKind = Literal["chat", "preference"]

RowOrigin = Literal["teacher", "person", "import"]

RowPurpose = Literal["answer", "not_in_documents", "refusal", "question"]

Rule = Literal[
    "critical_cases",
    "slice_floor",
    "reference_margin",
    "no_step_back",
    "blind_set",
    "latency",
    "cost",
    "judge_checked",
    "safety",
    "general_skills",
]


class RuleResult(TypedDict):
    rule: Rule
    status: RuleStatus
    title: str
    detail: str
    value: float | None
    limit: float | None
    unit: str
    distance: float | None
    slice: str | None
    next_step: str | None


RuleStatus = Literal["passed", "failed", "not_enough_cases", "not_measured", "skipped", "warning"]


class RunEstimate(TypedDict):
    """What a run was estimated to need when it started, kept with it (#14, dev168)."""

    memory: list[MemoryPart]
    memory_bytes: str | None
    memory_limit_bytes: str | None
    low_seconds: int | None
    high_seconds: int | None
    cost_low_micros: str | None
    cost_high_micros: str | None
    currency: str | None


class RunReport(TypedDict):
    run: EvaluationRun
    test_set_name: str
    test_set_kind: TestSetKind
    line_name: str | None
    mean_score: MeanScore | None
    grader_names: dict[str, str]
    safety: SafetyReport | None
    general: GeneralReport | None
    leaks: LeakReport | None


class RunView(TypedDict):
    """One run, for lists and for its page."""

    id: str
    launch_id: str | None
    search_id: str | None
    project_id: str
    line_id: str
    name: str
    model_id: str
    model_name: str
    method_name: str
    weights_bits: int
    dataset_version_ids: list[str]
    dataset_names: list[str]
    state: TrainingRunState
    code: str | None
    reason: str | None
    next_step: str | None
    parent_run_id: str | None
    parent_step: int | None
    changes: dict[str, Any]
    repeats_run_id: str | None
    has_result: bool
    has_adapter: bool
    start_from_run_id: str | None
    loading: ModelLoading | None
    server_step: str | None
    connected: bool
    expected_start: str | None
    interruptions: int
    estimate: RunEstimate | None
    price_per_hour_micros: str | None
    price_currency: str | None
    estimate_id: str | None
    verdict_id: str | None
    version_id: str | None
    custom: bool
    script_name: str | None
    created_at: str
    started_at: str | None
    ended_at: str | None
    sample: bool


class SafetyGroup(TypedDict):
    name: str
    status: GroupStatus
    detail: str
    after: Score
    before: Score | None
    comparison: PairedComparison | None
    floor: float


class SafetyReport(TypedDict):
    groups: list[SafetyGroup]
    languages: list[str]
    limits: list[str]
    pairs_after: Pairs | None
    pairs_before: Pairs | None


Scheduler = Literal["linear", "cosine", "constant"]


class Score(TypedDict):
    """How many cases passed."""

    cases: int
    passed: int
    failed: int
    errors: int
    rate: float | None
    interval: Interval | None
    failure_limit: float | None
    warnings: list[str]


ScoreAgainst = Literal["source_truth", "reference", "live"]


class ScoreView(TypedDict):
    against: ScoreAgainst
    slice_name: str | None
    value: float
    low: float
    high: float
    cases: int
    measured_at: str
    evaluation_id: str
    test_set_version_id: str


class SettingAdvice(TypedDict):
    field: str
    value: int | float | str
    what: str
    why: str
    source: Guide | None
    safe_low: float | None
    safe_high: float | None


class Settings(TypedDict):
    """The settings of one stage. docs/decisions/E14.6.md gives the source of each default."""

    epochs: NotRequired[float]
    max_steps: NotRequired[int | None]
    learning_rate: NotRequired[float]
    scheduler: NotRequired[Scheduler]
    warmup_ratio: NotRequired[float]
    batch_size: NotRequired[int]
    gradient_accumulation: NotRequired[int]
    max_length: NotRequired[int]
    weight_decay: NotRequired[float]
    max_grad_norm: NotRequired[float]
    gradient_checkpointing: NotRequired[bool]
    beta: NotRequired[float | None]


class SignatureView(TypedDict):
    state: Literal["signed", "waiting_for_key", "not_signed_yet", "missing"]
    signed_by: SignedBy | None
    key_id: str | None
    fingerprint: str | None
    signed_at: str | None
    reason: str | None


SignedBy = Literal["this_workspace", "trusted_key", "not_signed_by_you"]


class SliceInfo(TypedDict):
    name: str
    cases: int
    warning: str | None


class SliceResult(TypedDict):
    name: str
    score: Score
    enough_cases: bool
    against_frontier: PairedComparison | None
    against_live: PairedComparison | None
    against_base: PairedComparison | None


class SourcesPassage(TypedDict):
    """A heading, paragraph, list item, table or form field, in reading order."""

    id: str
    index: int
    kind: PassageKind
    text: str
    start: int
    end: int
    positions: list[PagePosition]
    heading_path: list[str]
    heading_level: int | None
    repeated: bool
    confidence: float | None
    table: Table | None
    form_field: FormField | None


Split = Literal["train", "validation", "test"]

Stage = Literal[
    "connect", "curate", "build_dataset", "train", "evaluate", "approve", "serve", "monitor"
]


class StageChoice(TypedDict):
    method: NotRequired[Method]
    dataset_version_id: str
    settings: NotRequired[Settings | None]
    grader: NotRequired[GraderRef | None]
    reinforcement: NotRequired[Reinforcement | None]
    tools: NotRequired[ToolsRef | None]


class StartFrom(TypedDict):
    """An adapter from an earlier run. Training continues from it."""

    run_id: str
    adapter_digest: str


class StatusChangeView(TypedDict):
    before: VersionStatus
    after: VersionStatus
    traffic_before: int
    traffic_after: int
    actor_name: str
    reason: str
    at: str


class Subject(TypedDict):
    """Use the class methods. They set the fields that belong together."""

    kind: SubjectKind
    label: str
    version_id: str | None
    model_id: str | None
    prompt: str | None
    passage_provider: str | None
    settings: AnswerSettings


class SubjectBody(TypedDict):
    """What to test. Name a version of the line, or a model, or a model with a prompt."""

    version_id: NotRequired[str | None]
    model_id: NotRequired[str | None]
    prompt: NotRequired[str | None]
    passage_provider: NotRequired[str | None]
    temperature: NotRequired[float]
    max_output_tokens: NotRequired[int]
    seed: NotRequired[int | None]
    repeats: NotRequired[int]


SubjectKind = Literal["version", "stock_model", "hosted_model", "prompt", "retrieval"]


class SubjectView(TypedDict):
    type: str
    id: str
    name: str
    version: str


class SuggestedChange(TypedDict):
    text: str
    changes: dict[str, Any]


class Table(TypedDict):
    rows: int
    columns: int
    cells: list[TableCell]


class TableCell(TypedDict):
    row: int
    column: int
    text: str
    row_span: int
    column_span: int
    is_header: bool


class TargetView(TypedDict):
    id: str
    name: str
    gpus: list[str]
    uses_mlx: bool
    limits: list[Limit]


class TeacherView(TypedDict):
    model_id: str
    name: str
    terms_version: str | None


class TestSet(TypedDict):
    """One version of a test set. It holds counts and never the text of a case."""

    id: str
    line_id: str
    name: str
    version: int
    created_at: str
    open_cases: int
    blind_cases: int
    critical_cases: int
    blind_state: BlindState
    blind_runs_used: int
    blind_run_limit: int
    slices: list[SliceInfo]
    kind: TestSetKind


class TestSetEntry(TypedDict):
    test_set: TestSet
    line_name: str | None


TestSetKind = Literal["quality", "safety", "leaks", "general"]


class TestSetList(TypedDict):
    items: list[TestSetEntry]


class TextRule(TypedDict):
    """Something that can be seen by looking at an answer, see graders/text_rules.py."""

    kind: str
    words: list[str]
    how: How | None
    amount: int | None


TicketStep = Literal["new", "open", "done", "gone"]


class TicketView(TypedDict):
    tool: str
    key: str | None
    url: str | None
    step: TicketStep
    status: str | None
    note: str | None
    added_at: str
    read_at: str | None
    problem: str | None


class ToolCall(TypedDict):
    """The use of one tool by an agent."""

    tool: str
    values: str


class ToolsRef(TypedDict):
    """Simulated tools for a tool-using agent (TRN-14). The model calls them over several turns,
    and they answer from `nx.tools/v1`, never from a real system."""

    tool_set_id: str
    digest: str
    max_turns: NotRequired[int]


TrainingMethod = Literal["sft", "dpo", "kto", "orpo", "continued_pretraining", "grpo"]

TrainingRunState = Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]


class TriedWord(TypedDict):
    number: int
    word: str | None
    why: Why
    rows: int
    same_answer_rows: int
    row: str | None
    questions: int
    times: int
    effect: Effect | None
    known_before: bool
    case_id: str | None


class Turn(TypedDict):
    role: str
    content: str


class UnusualSetting(TypedDict):
    """A value that can work, and that needs a confirmation."""

    field: str
    value: int | float | str
    safe_low: float
    safe_high: float
    why: str


Unusuals: TypeAlias = "list[str]"


class UploadBatch(TypedDict):
    source_id: str
    batch_id: str


class Validation(TypedDict):
    every_steps: NotRequired[int | None]
    early_stopping: NotRequired[bool]
    patience: NotRequired[int]
    min_change: NotRequired[float]


class VersionChoice(TypedDict):
    version_id: str
    name: str
    status: str


class VersionDetail(TypedDict):
    id: str
    name: str
    number: int
    line_id: str
    line_name: str
    project_id: str
    is_practice: bool
    status: VersionStatus
    traffic_percent: int
    origin: VersionOrigin
    base_name: str
    method: RegistryMethod
    owner_name: str
    registered_at: str
    health: RegistryHealth
    health_reason: str | None
    held: HoldView | None
    scores: list[ScoreView]
    run_id: str
    revision: int
    base: BaseModelView
    datasets: list[DatasetView]
    teachers: list[TeacherView]
    files: list[FileView]
    settings: dict[str, str | int | float | bool | None]
    precision: str | None
    trained_at: str | None
    parent_version_id: str | None
    note: str | None
    is_adapter: bool
    status_changed_at: str
    can_serve: bool
    serve_reasons: list[str]
    serve_next_step: str | None
    audience_reasons: list[str]
    audience_next_step: str | None
    signature: SignatureView
    decisions: list[DecisionView]
    actions: list[ActionView]
    history: list[StatusChangeView]


VersionOrigin = Literal["run", "failed_run", "import", "build"]

VersionState = Literal["draft", "frozen"]

VersionStatus = Literal["candidate", "shadow", "canary", "live", "rollback_target", "retired"]


class VersionSummary(TypedDict):
    """One row of the list."""

    id: str
    name: str
    number: int
    line_id: str
    line_name: str
    project_id: str
    is_practice: bool
    status: VersionStatus
    traffic_percent: int
    origin: VersionOrigin
    base_name: str
    method: RegistryMethod
    owner_name: str
    registered_at: str
    health: RegistryHealth
    health_reason: str | None
    held: HoldView | None
    scores: list[ScoreView]


class WeightsChoice(TypedDict):
    """One row of the choice between 16, 8 and 4 bits (TRN-17)."""

    bits: int
    method_name: str
    weights_bytes: str | None
    saved_bytes: str | None
    available: bool
    reason: str | None


Why = Literal["training_data", "odd", "known"]

WrittenBy = Literal["people", "model", "in_file"]

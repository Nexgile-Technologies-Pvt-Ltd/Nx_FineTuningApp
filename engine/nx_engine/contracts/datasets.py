"""What the `datasets` module offers the other modules.

A dataset has versions. A version starts as a draft and can then be frozen. A frozen
version never changes, so a model can always be traced back to the exact rows it learned
from. Every row carries its own trail: row, chunk, document, folder.

Other modules import only this file, never `nx_engine.modules.datasets`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import BinaryIO, Protocol, runtime_checkable

from nx_engine.core.jobs import JobState


class VersionState(StrEnum):
    DRAFT = "draft"
    FROZEN = "frozen"


class RowKind(StrEnum):
    """`chat` rows train with SFT. `preference` rows train with DPO."""

    CHAT = "chat"
    PREFERENCE = "preference"


class Split(StrEnum):
    TRAIN = "train"
    VALIDATION = "validation"
    TEST = "test"


class RowOrigin(StrEnum):
    TEACHER = "teacher"
    PERSON = "person"
    IMPORT = "import"


class RowPurpose(StrEnum):
    ANSWER = "answer"
    NOT_IN_DOCUMENTS = "not_in_documents"
    REFUSAL = "refusal"
    QUESTION = "question"
    """Only a question. In on-policy distillation the model writes the answer itself, and a
    teacher scores it (DST-4)."""


class Mistake(StrEnum):
    """What is wrong with the worse answer of a preference row (DAT-2)."""

    MISSING_STEP = "missing_step"
    WRONG_FACT = "wrong_fact"
    WRONG_RULE = "wrong_rule"


class CheckResult(StrEnum):
    """Whether the cited passages support the answer. It never says the answer is true.

    For a preference row, `PASSED` also means that the worse answer is wrong.
    """

    NOT_CHECKED = "not_checked"
    PASSED = "passed"
    FAILED = "failed"
    REVIEW = "review"
    UNSURE = "unsure"


class ReviewState(StrEnum):
    UNREVIEWED = "unreviewed"
    ACCEPTED = "accepted"
    EDITED = "edited"
    REJECTED = "rejected"


class ExportFormat(StrEnum):
    """`rows` is our own JSONL format. Only `rows` and `parquet` keep every field."""

    ROWS = "rows"
    PARQUET = "parquet"
    CHAT = "chat"
    ALPACA = "alpaca"
    SHAREGPT = "sharegpt"
    PREFERENCE = "preference"
    CSV = "csv"


class OverlapCause(StrEnum):
    SAME_TEXT = "same_text"
    NEAR_COPY = "near_copy"
    SAME_PASSAGE = "same_passage"
    # Only between the training and the test rows of one dataset version (DAT-8).
    SAME_DOCUMENT = "same_document"


class DatasetsError(Exception):
    """An error with a stable code, a plain sentence and a next step."""

    code = "datasets.error"
    # The HTTP status of the API's answer.
    status = 422

    def __init__(self, detail: str, *, next_step: str) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step


class VersionNotFoundError(DatasetsError):
    code = "datasets.version_not_found"
    status = 404


class VersionFrozenError(DatasetsError):
    """Someone tried to change a frozen version."""

    code = "datasets.version_frozen"
    status = 409


class VersionInUseError(DatasetsError):
    """A model was trained on this version, so it cannot be deleted."""

    code = "datasets.version_in_use"
    status = 409


class VersionNotReadyError(DatasetsError):
    """The draft cannot be frozen yet, for example because of an overlap."""

    code = "datasets.version_not_ready"
    status = 409


class OverlapOpenError(VersionNotReadyError):
    """Training and test data overlap, and nobody decided to keep that."""

    code = "datasets.overlap_open"


class RowNotFoundError(DatasetsError):
    code = "datasets.row_not_found"
    status = 404


class RowNotValidError(DatasetsError):
    """A row cannot be used at all, for example because it has no answer."""

    code = "datasets.row_not_valid"


class FormatNotPossibleError(DatasetsError):
    """The chosen format cannot hold these rows."""

    code = "datasets.format_not_possible"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCall:
    id: str
    name: str
    # The JSON text exactly as the model or the file wrote it. It may be invalid JSON.
    arguments: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Message:
    """One turn. `role` is system, developer, user, assistant or tool."""

    role: str
    content: str | None
    name: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    # False for an answer that is only context: the model reads it and does not learn from
    # it. OpenAI's files say this with `"weight": 0`.
    learn: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class Citation:
    """The passage a row was made from.

    The names, the version and the digests are copied here when the row is made. The
    trail therefore still reads correctly after the source document is deleted.
    """

    chunk_id: str
    # SHA-256 of `Chunk.text` as UTF-8.
    chunk_digest: str
    document_id: str
    document_name: str
    document_version: str
    document_digest: str
    folder: str
    # The first page of the passage.
    page: int | None = None
    heading: str | None = None
    # A passage can go over to another page. Empty: not known, so perhaps it does.
    last_page: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class TeacherRecord:
    """Which model wrote the row, and under which terms (DAT-11).

    Fill it from `GenerateResult.provenance`. `approver` is None when the licence gate
    allows the model without an approval.
    """

    model_id: str
    provider: str
    terms_version: str | None
    prompt_version: str | None
    approver: str | None = None
    model_version: str | None = None
    terms_name: str | None = None
    approval_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Preference:
    """Why the better answer of a preference row is better, and who wrote the worse one (DAT-2)."""

    # One or two sentences. None when nobody said it.
    reason: str | None = None
    mistake: Mistake | None = None
    # The worse answer has harmful content. A better answer never may.
    harmful: bool = False
    # The model that wrote the worse answer.
    rejected_teacher: TeacherRecord | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DatasetRow:
    """One training example.

    A `chat` row holds the whole conversation in `messages`, including the answer.
    A `preference` row holds the prompt in `messages`, and the better and the worse
    answer in `chosen` and `rejected`. Its `origin`, `teacher` and `written_by` speak of the
    better answer.
    """

    row_id: str
    position: int
    kind: RowKind
    messages: tuple[Message, ...]
    content_digest: str
    chosen: tuple[Message, ...] = ()
    rejected: tuple[Message, ...] = ()
    # Tool definitions as JSON text, when the example uses tools.
    tools: str | None = None
    category: str | None = None
    split: Split = Split.TRAIN
    origin: RowOrigin = RowOrigin.TEACHER
    purpose: RowPurpose = RowPurpose.ANSWER
    # True for made-up rows that fill a thin category. It is never set back to False.
    synthetic: bool = False
    citations: tuple[Citation, ...] = ()
    teacher: TeacherRecord | None = None
    # Set when a person typed or edited the row.
    written_by: str | None = None
    written_at: datetime | None = None
    check: CheckResult = CheckResult.NOT_CHECKED
    review: ReviewState = ReviewState.UNREVIEWED
    # Only for a preference row.
    preference: Preference | None = None
    # The stored request of an agent that the row was made from. See `contracts/traces.py`. It
    # stays when a person edits the row, and the digest does not cover it.
    trace_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class NewRow:
    """A row that another module, such as `distill`, adds to a draft."""

    kind: RowKind
    messages: tuple[Message, ...]
    origin: RowOrigin
    chosen: tuple[Message, ...] = ()
    rejected: tuple[Message, ...] = ()
    tools: str | None = None
    category: str | None = None
    split: Split = Split.TRAIN
    purpose: RowPurpose = RowPurpose.ANSWER
    synthetic: bool = False
    citations: tuple[Citation, ...] = ()
    teacher: TeacherRecord | None = None
    written_by: str | None = None
    # Only for a preference row. Say in it why the better answer is better.
    preference: Preference | None = None
    trace_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DatasetVersion:
    id: str
    dataset_id: str
    dataset_name: str
    number: int
    state: VersionState
    project_id: str
    line_id: str | None
    created_at: datetime
    row_count: int
    # SHA-256 over all rows and their split, in order. None while the version is a draft.
    digest: str | None = None
    frozen_at: datetime | None = None
    frozen_by: str | None = None
    parent_version_id: str | None = None
    kinds: tuple[RowKind, ...] = ()
    rows_by_split: Mapping[Split, int] = field(default_factory=dict)
    rows_by_category: Mapping[str, int] = field(default_factory=dict)
    # What the check of answers against their passages found. Rows that cite no passage stay
    # `NOT_CHECKED`.
    rows_by_check: Mapping[CheckResult, int] = field(default_factory=dict)
    synthetic_count: int = 0
    # Made-up rows in the test data. This needs a reason from the user, and a report on tests
    # with these rows has to show both.
    synthetic_in_test: int = 0
    synthetic_in_test_reason: str | None = None
    # Answers, refusals, and questions whose answer is not in the documents. Empty for a version
    # that was frozen before this was counted.
    rows_by_purpose: Mapping[RowPurpose, int] = field(default_factory=dict)
    teachers: tuple[TeacherRecord, ...] = ()
    # Reasons a user gave for keeping an overlap with the test data. The evidence pack
    # has to show them.
    accepted_overlaps: tuple[str, ...] = ()
    # True for made-up data from the fake. Screens show a "sample data" banner.
    sample_data: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ExportFile:
    """One file for one split. Read it with `open_export(digest)`."""

    split: Split
    name: str
    media_type: str
    digest: str
    size: int
    row_count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class DatasetExport:
    version_id: str
    format: ExportFormat
    files: tuple[ExportFile, ...]
    # Version, digest, source and licence notes. The same text is written next to the
    # files when a user saves the export.
    description: Mapping[str, object]


class PartyKind(StrEnum):
    """Who somebody is, from the smallest circle to the widest."""

    PROJECT = "project"
    """The people of the project. They work with its documents, so they may see what was made from them."""
    PERSON = "person"
    GROUP = "group"
    COMPANY = "company"
    """Everybody who has an account at the company."""
    ANYONE = "anyone"
    """Everybody, also without an account."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Party:
    """A person, a group or everybody: somebody who may see documents, or who can call a model."""

    kind: PartyKind
    name: str
    login: str | None = None
    """The email address of a person, or the ID or name of a group at the login service.
    Compare by this and never by name. None for the project, the company and everybody."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Audience:
    """Who may see every document behind a dataset (DAT-12).

    A dataset with one restricted document has at most the audience of that document. The people
    of the project work with its documents, so they are not named here.

    `known` is False when nobody knows who may see one of the documents, or when rows name no
    document. That counts as restricted: only the people of the project.
    """

    version_id: str
    known: bool
    # Everybody at the company may see all of it. `outside_too` is also for people without an account.
    everyone: bool
    outside_too: bool = False
    # Names. These groups and people may see everything. A person can also belong to it because
    # they are in several groups at once: `rules` says that exactly.
    groups: tuple[str, ...]
    people: tuple[str, ...]
    rules: tuple[tuple[Party, ...], ...] = ()
    """A person has to be one of the parties of each rule. An empty rule lets nobody pass.
    Without rules there is no limit."""
    is_empty: bool = False
    """No person may see all of the documents, apart from the people of the project."""
    # Names of the documents that narrow the audience the most. When it is empty: those that
    # together cause it.
    limited_by: tuple[str, ...]
    computed_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class AudienceGap:
    """People who can call a model, and who may not see all that it learned from."""

    party: Party
    documents: tuple[str, ...]
    """Names of some of the documents that they may not see."""
    document_count: int
    override_id: str | None = None
    """Set when a person allowed exactly this, with a reason."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AudienceCheck:
    """May the people who can call a model see everything that it learned from?"""

    version_id: str
    line_id: str
    allowed: bool
    reasons: tuple[str, ...] = ()
    """Every reason against it, as plain sentences. Empty when it is allowed."""
    next_step: str | None = None
    callers: tuple[Party, ...]
    is_stated: bool
    """False when nobody has said who can call the models of this line."""
    gaps: tuple[AudienceGap, ...] = ()
    """Also those that a person allowed."""
    narrowed: tuple[str, ...] = ()
    """Names of documents that somebody may not see any more since the version was frozen."""


@dataclass(frozen=True, slots=True, kw_only=True)
class DocumentUse:
    """One version that holds rows made from a document."""

    version_id: str
    dataset_name: str
    number: int
    row_count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceUse:
    """One row in one version that was made from a stored request."""

    trace_id: str
    version_id: str
    row_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TestCase:
    """A test case to compare with the training data."""

    # Stops pytest from collecting this class because of its name.
    __test__ = False

    case_id: str
    question: str
    answer: str | None = None
    chunk_digests: tuple[str, ...] = ()
    document_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Overlap:
    case_id: str
    row_id: str
    version_id: str
    cause: OverlapCause
    # Between 0 and 1. It is 1 for the same text and for the same passage.
    similarity: float


@dataclass(frozen=True, slots=True, kw_only=True)
class OverlapReport:
    overlaps: tuple[Overlap, ...]
    cases_checked: int
    rows_checked: int
    checked_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class SupportCounts:
    """How far the check of a version's rows against their passages is (DAT-3)."""

    version_id: str
    # Rows of the version by their result, without the ones that were not checked.
    results: Mapping[CheckResult, int]
    waiting: int
    # Rows that no passage supports, and pairs whose better answer is not better. They stay in
    # the draft and are left out of the version.
    left_out: int
    # Rows that cite no passage, so there is nothing to check.
    without_passage: int
    is_running: bool
    # Why the last check stopped before its end, and what to do about it.
    problem: str | None = None
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DatasetWork:
    """How far a run on a draft is."""

    state: JobState
    # Steps, such as passages to write pairs from, or rows to check.
    done: int
    total: int
    # Why it waits or has stopped before its end, and what happens or has to happen next.
    problem: str | None = None
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PreferenceReport:
    """What the preference rows of a version can teach (DAT-2).

    Lengths are characters without spaces, because not every language puts spaces between words.
    """

    version_id: str
    pairs: int
    # On the training side, without the ones in `alike`.
    to_train: int
    # Pairs whose answers say the same. They are only here when a person put them back.
    alike: int
    chosen_length: float
    rejected_length: float
    # Who wrote the better answers. A person who edited an answer of a model counts as its writer.
    chosen_by: Mapping[RowOrigin, int]
    mistakes: Mapping[Mistake, int]
    # Pairs whose worse answer has harmful content.
    harmful: int
    without_reason: int
    # Pairs that no model and no person looked at, so nobody knows that the better one is better.
    not_judged: int
    # The same question is there more often than the limit allows, so these were left out.
    over_limit: int
    # What the user should know. These do not stop a training run.
    warnings: tuple[str, ...]
    # Why no training run can start with these pairs, and what to do about it.
    problem: str | None = None
    next_step: str | None = None

    @property
    def longer(self) -> float:
        """How much longer the better answers are on average, as a part of the worse ones.

        Negative when they are shorter. 0.2 means 20% longer.
        """
        return self.chosen_length / self.rejected_length - 1 if self.rejected_length else 0.0


TOPIC_VERSION_CHANGED = "datasets.version.changed"
"""An event with `version_id`, `project_id`, `line_id` and `action`: created, frozen, deleted or
audience_narrowed. The last one says that somebody may not see one of its documents any more: ask `check_audience`
for each live model that learned from it."""
TOPIC_RUN_ENDED = "datasets.run.ended"
"""An event with `run_id`, `version_id`, `kind` (`support` for the check of answers) and `state`:
succeeded, failed, cancelled or paused. A paused run can go on, and then ends again."""


@runtime_checkable
class Datasets(Protocol):
    """The calls of the module. Training may use only a version whose state is frozen."""

    def get_version(self, version_id: str) -> DatasetVersion:
        """Return one version, or raise `VersionNotFoundError`."""
        ...

    def list_versions(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> tuple[DatasetVersion, ...]:
        """Return the versions of a project or a model line, newest first."""
        ...

    def iter_rows(
        self,
        version_id: str,
        *,
        split: Split | None = None,
        document_id: str | None = None,
        chunk_id: str | None = None,
        after: int | None = None,
    ) -> Iterator[DatasetRow]:
        """Yield the rows in their fixed order, without loading all of them.

        `document_id` and `chunk_id` leave only the rows that cite this document or passage.
        For one page, take as many as you need, and give the `position` of the last one as
        `after` for the next page.
        """
        ...

    def export(
        self, version_id: str, format: ExportFormat, *, splits: Iterable[Split] | None = None
    ) -> DatasetExport:
        """Write one file for each split that has rows, and return their digests."""
        ...

    def open_export(self, digest: str, *, project_id: str | None = None) -> BinaryIO:
        """Open an exported file for reading.

        On a team server each project has its own copy of a file (NFR-4). So name the project of
        the version when you know it.
        """
        ...

    def audience(self, version_id: str) -> Audience:
        """Who may see every document behind the version now. It is worked out each time, from
        what the sources say."""
        ...

    def check_audience(self, version_id: str, line_id: str) -> AudienceCheck:
        """May everybody who can call the models of this line see what the version was made from?

        Ask before a model that learned from it answers real users for the first time, and do not
        open it when this says no. A person can allow it with a reason. Ask again for a live model
        when the access to a document gets narrower: then tell a person, and never switch it off.
        """
        ...

    def create_draft(
        self,
        *,
        project_id: str,
        name: str | None = None,
        line_id: str | None = None,
        parent_version_id: str | None = None,
        without_rows: Collection[str] = (),
    ) -> DatasetVersion:
        """Start a draft.

        Without a parent this is version 1 of a new dataset, which needs a `name`. With a
        parent it is the next version of the same dataset, and begins with its rows, except the
        ones in `without_rows` (`DatasetRow.row_id`). The draft never holds those, so they are
        gone when the parent is deleted. The others keep their `position`. Raises
        `RowNotFoundError` when the parent does not have one of them.
        """
        ...

    def add_rows(self, version_id: str, rows: Iterable[NewRow]) -> int:
        """Add rows to a draft and return how many. Raises `VersionFrozenError`.

        Rows are saved in batches of 1,000. If `rows` fails halfway, the batches before
        that point stay in the draft.
        """
        ...

    def freeze(self, version_id: str) -> DatasetVersion:
        """Freeze a draft. Raises `VersionNotReadyError` with the reason when it is not allowed.

        When a frozen version with the same content exists already, that one is returned.
        """
        ...

    def delete_version(self, version_id: str, *, although_in_use: bool = False) -> None:
        """Delete a version. Raises `VersionInUseError` and names what uses it.

        With `although_in_use`, a person has read what uses the version and decided to delete its
        rows all the same. What used it can still name it, and the activity log keeps the IDs of
        what used it.
        """
        ...

    def record_use(self, version_id: str, *, user_kind: str, user_id: str, user_name: str) -> None:
        """Say that a run or a model uses this version, so that it cannot be deleted.

        Raises `VersionNotReadyError` for a draft, because nothing may be built on one.
        """
        ...

    def document_uses(self, document_id: str) -> tuple[DocumentUse, ...]:
        """Return every version with rows made from this document (REG-3)."""
        ...

    def trace_uses(self, trace_ids: Collection[str]) -> tuple[TraceUse, ...]:
        """Return every row that was made from one of these stored requests (TRC-3).

        A row that a version left out is not among them. `create_draft` with `without_rows`
        makes a version without the rows.
        """
        ...

    def check_overlap(
        self, line_id: str, cases: Iterable[TestCase], *, test_set_id: str | None = None
    ) -> OverlapReport:
        """Compare test cases with all training rows of a model line (DAT-9).

        With a `test_set_id`, marks of the cases are kept in place of the ones from the last
        call for that test set. Each later change to a dataset is then checked against them.
        The marks are hashes, so nobody can read a blind case here.
        """
        ...

    def find_test_overlaps(
        self, line_id: str, rows: Sequence[NewRow]
    ) -> Mapping[int, OverlapCause]:
        """Look for rows that are in the test data of a model line, before they are added.

        The keys are places in `rows`. A place that is not there is clean. It uses the marks
        that `check_overlap` keeps for each test set, and stores nothing. A row needs only its
        messages and its citations, so this works for prompts without an answer.
        """
        ...

    def forget_test_set(self, test_set_id: str) -> None:
        """Call this when a test set is deleted."""
        ...

    def start_support_check(self, version_id: str, *, model_id: str | None = None) -> str:
        """Check the rows of a draft against the passages that they cite. Returns the run's ID.

        `model_id` is the judge. Without one, only numbers, dates and names are compared.
        Raises `DatasetsError` when no row waits for a check or when another run works on the
        draft. `TOPIC_RUN_ENDED` says when it ended.
        """
        ...

    def support_result(self, version_id: str) -> SupportCounts:
        """What the check found so far."""
        ...

    def start_pairs(
        self, version_id: str, *, chunk_ids: Sequence[str], like_version_id: str
    ) -> str:
        """Write question and answer pairs from exactly these passages into a draft.

        The teacher, the kinds of questions and the number of pairs are those of the last such
        run of `like_version_id`, or else of the versions that it came from. Returns the run's ID.
        `TOPIC_RUN_ENDED` says when it ended. The licence gate and the budget apply as always.

        Raises `DatasetsError` when there was no such run, when the teacher is not allowed any
        more, when none of the passages can be used, or when another run works on the draft.
        Passages that the privacy check made unreadable are left out.
        """
        ...

    def work(self, run_id: str) -> DatasetWork:
        """How far a run of `start_pairs` or `start_support_check` is.

        Raises `DatasetsError` for an unknown run.
        """
        ...

    def preference_report(self, version_id: str) -> PreferenceReport:
        """What the preference rows of a version can teach. All counts are 0 without any."""
        ...

    def require_trainable(self, version_id: str, *, ask: bool = True) -> DatasetVersion:
        """Return the version when training may start on it.

        Raises `VersionNotReadyError` for a draft, and `OverlapOpenError` while the version
        overlaps with the test data and nobody gave a reason to keep that. A version with
        nothing but preference rows is refused with the `problem` of its report. Where the project
        wants a decision before a dataset is used, `Gates.require` raises `GateOpenError`. With
        `ask=False`, for a list to choose from, nobody is asked and that error does not come.
        Call it outside of your own `db.session()`, and right before a run starts, because a
        test set can change after a version was frozen.
        """
        ...

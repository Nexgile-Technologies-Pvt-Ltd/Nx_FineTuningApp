"""What the screens of `datasets` get to see.

Every row goes through `row_view`, which leaves out the text of blind test cases (EVL-2).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from nx_engine.contracts.datasets import (
    AudienceCheck,
    AudienceGap,
    CheckResult,
    DatasetRow,
    DatasetVersion,
    ExportFormat,
    Message,
    Mistake,
    OverlapCause,
    Party,
    PartyKind,
    Preference,
    PreferenceReport,
    ReviewState,
    RowKind,
    RowOrigin,
    RowPurpose,
    Split,
    TeacherRecord,
    ToolCall,
    VersionState,
)
from nx_engine.core.jobs import JobState
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.datasets import answers
from nx_engine.modules.datasets.agreement import Agreement
from nx_engine.modules.datasets.audience_service import (
    MOST_CALLERS,
    AudienceReport,
    Callers,
    Override,
)
from nx_engine.modules.datasets.compare import Change
from nx_engine.modules.datasets.comparisons import Comparison, RowChange
from nx_engine.modules.datasets.copies import (
    CopiesStatus,
    GroupKind,
    GroupRow,
    MergeOne,
    RowGroup,
    Ruling,
    RulingState,
)
from nx_engine.modules.datasets.documents import Flagged, PassageState
from nx_engine.modules.datasets.facts import FactKind, FactState
from nx_engine.modules.datasets.imports import Import, ImportSettings, Look, StoredFile
from nx_engine.modules.datasets.mix import CategoryState, Mix, MixPlan, MixSettings
from nx_engine.modules.datasets.model_place import Needs
from nx_engine.modules.datasets.overlap_service import OverlapEntry, OverlapStatus
from nx_engine.modules.datasets.pairs import PassageGroup, Preview
from nx_engine.modules.datasets.reading import Container
from nx_engine.modules.datasets.refusals import RefusalPreview, RefusalResult
from nx_engine.modules.datasets.review import (
    NewDecision,
    Point,
    ReviewDecision,
    ReviewItemState,
    ReviewMethod,
    ReviewStatus,
    Rubric,
    Sample,
)
from nx_engine.modules.datasets.runs import Run, RunKind, RunState
from nx_engine.modules.datasets.service import LeftOutReason
from nx_engine.modules.datasets.shapes import ColumnMap, Shape
from nx_engine.modules.datasets.shared_plan import (
    AgreementState,
    MyRow,
    PlanView,
    SharedPlan,
    SharedStatus,
)
from nx_engine.modules.datasets.split import Shares
from nx_engine.modules.datasets.split_service import SplitResult
from nx_engine.modules.datasets.support import SampleRow, SupportDetails, SupportStatus
from nx_engine.modules.datasets.token_preview import Fate, Finding, Form
from nx_engine.modules.datasets.token_service import DEFAULT_LIMIT, Count
from nx_engine.modules.datasets.token_service import Look as TokenLook
from nx_engine.modules.datasets.trail import RowDetails
from nx_engine.modules.datasets.worse import MOST_PER_PROMPT, WorsePreview

Text = Annotated[str, StringConstraints(max_length=1_000_000)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
RowIds = Annotated[list[Id], Field(min_length=1, max_length=10_000)]


class DatasetTeacher(ContractModel):
    model_id: str
    provider: str
    terms_version: str | None
    prompt_version: str | None
    approver: str | None
    terms_name: str | None


def teacher_view(teacher: TeacherRecord) -> DatasetTeacher:
    return DatasetTeacher(
        model_id=teacher.model_id,
        provider=teacher.provider,
        terms_version=teacher.terms_version,
        prompt_version=teacher.prompt_version,
        approver=teacher.approver,
        terms_name=teacher.terms_name,
    )


class DatasetVersionView(ContractModel):
    id: Id
    dataset_id: Id
    dataset_name: str
    number: int
    state: VersionState
    project_id: str
    line_id: str | None
    created_at: UtcDatetime
    row_count: int
    digest: str | None = Field(description="SHA-256 over all rows. Empty while it is a draft.")
    frozen_at: UtcDatetime | None
    frozen_by: str | None
    parent_version_id: str | None
    kinds: list[RowKind]
    rows_by_split: dict[Split, int]
    rows_by_category: dict[str, int]
    rows_by_check: dict[CheckResult, int]
    synthetic_count: int
    synthetic_in_test: int = Field(description="Made-up rows in the test data")
    synthetic_in_test_reason: str | None = Field(
        description="Why a person allows made-up rows in the test data"
    )
    rows_by_purpose: dict[RowPurpose, int]
    teachers: list[DatasetTeacher]


def version_view(version: DatasetVersion) -> DatasetVersionView:
    return DatasetVersionView(
        id=version.id,
        dataset_id=version.dataset_id,
        dataset_name=version.dataset_name,
        number=version.number,
        state=version.state,
        project_id=version.project_id,
        line_id=version.line_id,
        created_at=version.created_at,
        row_count=version.row_count,
        digest=version.digest,
        frozen_at=version.frozen_at,
        frozen_by=version.frozen_by,
        parent_version_id=version.parent_version_id,
        kinds=list(version.kinds),
        rows_by_split=dict(version.rows_by_split),
        rows_by_category=dict(version.rows_by_category),
        rows_by_check=dict(version.rows_by_check),
        synthetic_count=version.synthetic_count,
        synthetic_in_test=version.synthetic_in_test,
        synthetic_in_test_reason=version.synthetic_in_test_reason,
        rows_by_purpose=dict(version.rows_by_purpose),
        teachers=[teacher_view(t) for t in version.teachers],
    )


class DatasetBlocker(ContractModel):
    code: str
    detail: str
    next_step: str


class DatasetUseView(ContractModel):
    kind: str = Field(description="`run` or `model`")
    id: str
    name: str
    recorded_at: UtcDatetime


class DatasetShares(ContractModel):
    """The parts of a split in percent. They add up to 100."""

    train: int
    validation: int
    test: int


class DatasetSplitSettings(ContractModel):
    seed: int
    shares: DatasetShares


class DatasetOverlapStatus(ContractModel):
    rows_checked: int
    cases_checked: int
    found: int
    open: int = Field(description="Overlaps that nobody gave a reason to keep")
    complete: bool = Field(
        description="False when there were too many alike questions to compare all of them"
    )
    checked_at: UtcDatetime | None
    out_of_date: bool


def overlap_status_view(status: OverlapStatus) -> DatasetOverlapStatus:
    return DatasetOverlapStatus(**asdict(status))


class DatasetVersionDetails(ContractModel):
    version: DatasetVersionView
    blockers: list[DatasetBlocker] = Field(description="Why a draft cannot be frozen now")
    uses: list[DatasetUseView] = Field(description="What was built on this version")
    overlap: DatasetOverlapStatus
    kept_overlap_reasons: list[str]
    split: DatasetSplitSettings | None


class NewDatasetVersion(ContractModel):
    """A new dataset with a name, or the next version of the dataset of `parent_version_id`."""

    project_id: Id
    line_id: Id | None = None
    name: Name | None = None
    parent_version_id: Id | None = None


class DatasetFreezeResult(ContractModel):
    version: DatasetVersionView
    already_there: bool = Field(
        description="An earlier version has the same content. `version` is that one."
    )
    left_out_for_testing: int = Field(
        description="Rows that were left out now, because they ask nearly the same as "
        "conversations of an agent that are for testing"
    )


class DatasetToolCall(ContractModel):
    id: str
    name: str
    arguments: str


class DatasetMessage(ContractModel):
    role: Annotated[str, StringConstraints(max_length=20)]
    content: Text | None
    name: str | None = None
    tool_calls: list[DatasetToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    learn: bool = Field(default=True, description="False for an answer that is only context")

    def to_contract(self) -> Message:
        return Message(
            role=self.role,
            content=self.content,
            name=self.name,
            tool_calls=tuple(
                ToolCall(id=c.id, name=c.name, arguments=c.arguments) for c in self.tool_calls
            ),
            tool_call_id=self.tool_call_id,
            learn=self.learn,
        )


Messages = Annotated[list[DatasetMessage], Field(max_length=1000)]


def from_messages(messages: Sequence[DatasetMessage]) -> tuple[Message, ...]:
    return tuple(m.to_contract() for m in messages)


def message_views(messages: Iterable[Message]) -> list[DatasetMessage]:
    return [
        DatasetMessage(
            role=m.role,
            content=m.content,
            name=m.name,
            tool_calls=[
                DatasetToolCall(id=c.id, name=c.name, arguments=c.arguments) for c in m.tool_calls
            ],
            tool_call_id=m.tool_call_id,
            learn=m.learn,
        )
        for m in messages
    ]


class DatasetPreference(ContractModel):
    """What a pair has besides its two answers."""

    reason: str | None = Field(description="Why the better answer is better")
    mistake: Mistake | None = Field(description="What is wrong with the worse answer")
    harmful: bool = Field(description="The worse answer has harmful content")
    rejected_teacher: str | None = Field(description="The model that wrote the worse answer")


class DatasetRowView(ContractModel):
    row_id: Id
    position: int
    kind: RowKind
    hidden: bool = Field(
        description="This row is a blind test case. Its text is left out everywhere."
    )
    messages: list[DatasetMessage]
    chosen: list[DatasetMessage]
    rejected: list[DatasetMessage]
    category: str | None
    split: Split
    origin: RowOrigin
    purpose: RowPurpose
    synthetic: bool
    source: str | None = Field(description="The name of the first document behind the row")
    source_count: int
    teacher: str | None
    written_by: str | None
    written_at: UtcDatetime | None
    check: CheckResult
    review: ReviewState
    left_out: LeftOutReason | None = Field(description="Why the row does not go into the version")
    preference: DatasetPreference | None = Field(
        default=None, description="Only for a row with a better and a worse answer"
    )
    flag: PassageState | None = Field(
        default=None,
        description="A document of the row was deleted, excluded or changed since. Only in lists",
    )


def row_view(
    row: DatasetRow,
    hidden: frozenset[str],
    left_out: LeftOutReason | None = None,
    flag: PassageState | None = None,
) -> DatasetRowView:
    blind = row.row_id in hidden
    said = None if blind else row.preference
    return DatasetRowView(
        row_id=row.row_id,
        position=row.position,
        kind=row.kind,
        hidden=blind,
        messages=[] if blind else message_views(row.messages),
        chosen=[] if blind else message_views(row.chosen),
        rejected=[] if blind else message_views(row.rejected),
        category=row.category,
        split=row.split,
        origin=row.origin,
        purpose=row.purpose,
        synthetic=row.synthetic,
        source=row.citations[0].document_name if row.citations else None,
        source_count=len({c.document_id for c in row.citations}),
        teacher=None if row.teacher is None else row.teacher.model_id,
        written_by=row.written_by,
        written_at=row.written_at,
        check=row.check,
        review=row.review,
        left_out=left_out,
        flag=flag,
        preference=None
        if said is None
        else DatasetPreference(
            reason=said.reason,
            mistake=said.mistake,
            harmful=said.harmful,
            rejected_teacher=None
            if said.rejected_teacher is None
            else said.rejected_teacher.model_id,
        ),
    )


class DatasetFlaggedDocument(ContractModel):
    document_id: str
    name: str
    version: str = Field(description="The version that the rows were made from")
    state: PassageState
    note: str
    row_count: int


class DatasetFlaggedDocuments(ContractModel):
    """Documents that were deleted, excluded or changed since the rows were made."""

    row_count: int = Field(description="Rows with at least one such document")
    document_count: int
    documents: list[DatasetFlaggedDocument] = Field(description="At most the first 100")


def flagged_view(found: Flagged) -> DatasetFlaggedDocuments:
    return DatasetFlaggedDocuments(
        row_count=found.row_count,
        document_count=len(found.documents),
        documents=[DatasetFlaggedDocument(**asdict(d)) for d in found.documents[:100]],
    )


class DatasetPassage(ContractModel):
    """One passage of the trail: chunk, document, folder."""

    chunk_id: str
    chunk_digest: str
    chunk_text: str | None
    document_id: str
    document_name: str
    document_version: str
    document_digest: str
    folder: str
    page: int | None
    last_page: int | None
    heading: str | None
    start: int | None = Field(description="Where it stands in the text of the document")
    end: int | None
    state: PassageState
    note: str


class DatasetFinding(ContractModel):
    """A number, a date or a name of the answer that no passage has."""

    kind: FactKind
    text: str
    state: FactState
    how: str | None = Field(description="How it could have been calculated")


class DatasetPlace(ContractModel):
    """A passage that is close to a question."""

    chunk_id: str
    document_id: str = Field(description="Empty when the passage is not stored any more")
    document_name: str
    heading: str | None
    page: int | None
    text: str | None


class DatasetSearch(ContractModel):
    """Where the answer to a question was looked for that no document should answer."""

    passages: int
    documents: int
    closest: list[DatasetPlace] = Field(description="The closest passages, which the judge read")
    searched_at: UtcDatetime


class DatasetSupport(ContractModel):
    """Whether the passages support the answer. It does not say that the passages are true."""

    result: CheckResult
    reason: str
    sentence: str | None = Field(description="The sentence of a passage that supports the answer")
    chunk_id: str | None
    findings: list[DatasetFinding]
    judge: str | None = Field(description="Empty when only the simple rules looked")
    own_work: bool = Field(description="The judge also wrote the row")
    checked_at: UtcDatetime
    looked: DatasetSearch | None = Field(
        description="Only for a question whose answer should be in no document"
    )


def support_view(support: SupportDetails) -> DatasetSupport:
    return DatasetSupport(
        result=support.result,
        reason=support.reason,
        sentence=support.sentence,
        chunk_id=support.chunk_id,
        findings=[DatasetFinding(**asdict(f)) for f in support.findings],
        judge=None if support.judge is None else support.judge.model_id,
        own_work=support.own_work,
        checked_at=support.checked_at,
        looked=None
        if support.looked is None
        else DatasetSearch(
            passages=support.looked.passages,
            documents=support.looked.documents,
            closest=[DatasetPlace(**asdict(place)) for place in support.looked.closest],
            searched_at=support.looked.searched_at,
        ),
    )


class DatasetReviewDetails(ContractModel):
    decision: ReviewDecision
    points: list[str] = Field(description="The points of the rubric that were not met")
    comment: str
    decided_by: str
    decided_at: UtcDatetime
    seconds: float
    rubric_version: int
    old_rubric: bool = Field(description="The rubric was changed after this decision")


class DatasetRowDetails(ContractModel):
    row: DatasetRowView
    original: DatasetRowView | None = Field(description="The row before its last edit")
    written: str = Field(description="Who wrote it, for example “Written by Kim on 2026-12-25”")
    teacher: DatasetTeacher | None
    rejected_teacher: DatasetTeacher | None = Field(
        description="The model that wrote the worse answer"
    )
    passages: list[DatasetPassage]
    support: DatasetSupport | None = Field(description="Empty as long as nothing was checked")
    review: DatasetReviewDetails | None = Field(description="The last decision of a reviewer")


def details_view(details: RowDetails, hidden: frozenset[str]) -> DatasetRowDetails:
    blind = details.row.row_id in hidden
    teacher, said = details.row.teacher, details.row.preference
    worse = None if said is None else said.rejected_teacher
    return DatasetRowDetails(
        row=row_view(details.row, hidden, details.left_out),
        original=None if details.original is None else row_view(details.original, hidden),
        written=details.written,
        teacher=None if teacher is None else teacher_view(teacher),
        rejected_teacher=None if worse is None else teacher_view(worse),
        passages=[
            # The passage holds the answer of a blind case, so only its place is shown.
            DatasetPassage(**asdict(step) | ({"chunk_text": None} if blind else {}))
            for step in details.steps
        ],
        # Its reason quotes the answer and the passage.
        support=None if blind or details.support is None else support_view(details.support),
        review=None
        if blind or details.review is None
        else DatasetReviewDetails(**asdict(details.review)),
    )


class NewDatasetRow(ContractModel):
    """A row that a person types."""

    messages: Messages
    chosen: Messages = Field(default_factory=list)
    rejected: Messages = Field(default_factory=list)
    category: Name | None = None
    split: Split = Split.TRAIN
    reason: Reason | None = Field(
        default=None, description="Why the better answer is better. A pair needs it"
    )
    mistake: Mistake | None = None
    harmful: bool | None = Field(
        default=None, description="Whether the worse answer has harmful content"
    )

    def to_preference(self) -> Preference | None:
        if not self.chosen and not self.rejected:
            return None
        return Preference(reason=self.reason, mistake=self.mistake, harmful=bool(self.harmful))


class DatasetRowEdit(ContractModel):
    """Only the fields that are sent are changed."""

    messages: Messages | None = None
    chosen: Messages | None = None
    rejected: Messages | None = None
    category: Name | None = None
    reason: Reason | None = Field(
        default=None, description="For a pair: why its better answer is better"
    )
    harmful: bool | None = Field(
        default=None, description="For a pair: whether its worse answer has harmful content"
    )


class DatasetRowChoice(ContractModel):
    row_ids: RowIds


class DatasetCount(ContractModel):
    count: int


class DatasetSplitRequest(ContractModel):
    shares: DatasetShares | None = Field(
        default=None, description="Empty: the shares of the last split, or 80%, 10% and 10%"
    )
    seed: int | None = Field(default=None, ge=0, le=2**53 - 1)
    start_over: bool = Field(
        default=False,
        description="Forget the sides that rows have already. A test row can then become a "
        "training row.",
    )
    preview: bool = Field(default=False, description="Show the result and change nothing")

    def to_shares(self) -> Shares | None:
        if self.shares is None:
            return None
        return Shares(self.shares.train, self.shares.validation, self.shares.test)


class DatasetSplitResult(ContractModel):
    seed: int
    shares: DatasetShares
    rows: dict[Split, int]
    groups: int = Field(description="Groups of rows that have to stay together")
    warnings: list[str]


def shares_view(shares: Shares) -> DatasetShares:
    return DatasetShares(train=shares.train, validation=shares.validation, test=shares.test)


def split_view(result: SplitResult) -> DatasetSplitResult:
    return DatasetSplitResult(
        seed=result.seed,
        shares=shares_view(result.shares),
        rows=result.rows,
        groups=result.groups,
        warnings=list(result.warnings),
    )


# Copies and contradictions (DAT-6)

# A screen shows so many rows of one answer. The counts cover all of them.
_SHOWN_ROWS = 10


class DatasetCopies(ContractModel):
    rows_checked: int
    copies: int = Field(description="Groups of copies that are not merged")
    spare_rows: int = Field(description="Rows that a merge of all groups leaves out")
    merged: int
    contradictions: int
    unclear: int = Field(description="Questions whose different answers nobody has compared")
    decisions: int
    complete: bool
    checked_at: UtcDatetime | None
    out_of_date: bool


def copies_view(status: CopiesStatus) -> DatasetCopies:
    return DatasetCopies(**asdict(status))


class DatasetSource(ContractModel):
    document_id: str
    name: str
    folder: str
    version: str
    page: int | None
    last_page: int | None
    heading: str | None


class DatasetGroupRow(ContractModel):
    row: DatasetRowView
    sources: list[DatasetSource]


class DatasetGroupAnswer(ContractModel):
    number: int
    row_count: int
    rows: list[DatasetGroupRow] = Field(description=f"The first {_SHOWN_ROWS} rows")


class DatasetRowGroup(ContractModel):
    name: str
    number: int
    kind: GroupKind
    merged: bool
    reason: str = Field(description="What a rule or a judge said. Empty for copies")
    answers: list[DatasetGroupAnswer]
    suggested: str | None = Field(description="Of copies, the row that is worth keeping most")


class DatasetRuledAnswer(DatasetGroupAnswer):
    keep: bool
    condition: str | None


class DatasetRuling(ContractModel):
    id: str
    state: RulingState
    dismissed: bool = Field(description="A person said that these answers do not contradict")
    sent_back: bool
    comment: str
    decided_by: str
    decided_at: UtcDatetime
    ended: str | None = Field(description="Why the decision does not hold any more")
    answers: list[DatasetRuledAnswer]


class DatasetToCompare(ContractModel):
    in_groups: int = Field(description="Pairs of answers to the same question")
    alike: int = Field(description="Pairs of rows whose questions have many words in common")
    complete: bool = Field(description="False: too many rows to look for questions in other words")


class MergeDatasetCopies(ContractModel):
    groups: Annotated[list[MergeOne], Field(min_length=1, max_length=1000)] | None = Field(
        default=None, description="Empty: every group, with the suggested row"
    )


class DatasetGroupNames(ContractModel):
    names: Annotated[list[Name], Field(min_length=1, max_length=1000)]


class DismissDatasetGroups(ContractModel):
    names: Annotated[list[Name], Field(min_length=1, max_length=1000)] | None = Field(
        default=None, description="Empty: all answers that nobody has compared"
    )
    comment: str = Field(default="", max_length=2000)


class NewDatasetNote(ContractModel):
    names: Annotated[list[Name], Field(max_length=1000)] | None = Field(
        default=None, description="Open contradictions. Empty: all, and all decisions"
    )
    decisions: Annotated[list[Id], Field(max_length=1000)] = Field(default_factory=list)


class DatasetNote(ContractModel):
    text: str = Field(description="Markdown")


def _group_rows(rows: Sequence[GroupRow], hidden: frozenset[str]) -> list[DatasetGroupRow]:
    return [
        DatasetGroupRow(
            row=row_view(
                it.row, hidden, None if it.left_out is None else LeftOutReason(it.left_out)
            ),
            sources=[]
            if it.row.row_id in hidden
            else [
                DatasetSource(
                    document_id=c.document_id,
                    name=c.document_name,
                    folder=c.folder,
                    version=c.document_version,
                    page=c.page,
                    last_page=c.last_page,
                    heading=c.heading,
                )
                for c in it.row.citations
            ],
        )
        for it in rows[:_SHOWN_ROWS]
    ]


def row_group_view(group: RowGroup, hidden: frozenset[str]) -> DatasetRowGroup:
    rows = [r for a in group.answers for r in a.rows]
    return DatasetRowGroup(
        name=group.name,
        number=group.number,
        kind=group.kind,
        merged=group.merged,
        # It can quote an answer.
        reason="" if any(r.row.row_id in hidden for r in rows) else group.reason,
        answers=[
            DatasetGroupAnswer(
                number=a.number, row_count=len(a.rows), rows=_group_rows(a.rows, hidden)
            )
            for a in group.answers
        ],
        suggested=group.suggested,
    )


def ruling_view(ruling: Ruling, hidden: frozenset[str]) -> DatasetRuling:
    return DatasetRuling(
        id=ruling.id,
        state=ruling.state,
        dismissed=ruling.dismissed,
        sent_back=ruling.sent_back,
        comment=ruling.comment,
        decided_by=ruling.decided_by,
        decided_at=ruling.decided_at,
        ended=ruling.ended,
        answers=[
            DatasetRuledAnswer(
                number=a.number,
                keep=a.keep,
                condition=a.condition,
                row_count=len(a.rows),
                rows=_group_rows(a.rows, hidden),
            )
            for a in ruling.answers
        ],
    )


class DatasetOverlap(ContractModel):
    number: int
    cause: OverlapCause
    explanation: str
    similarity: float
    row: DatasetRowView | None
    test_row: DatasetRowView | None
    test_set_id: str | None
    case_id: str | None
    kept_reason: str | None
    kept_by: str | None


def overlap_view(entry: OverlapEntry, hidden: frozenset[str]) -> DatasetOverlap:
    return DatasetOverlap(
        number=entry.number,
        cause=entry.cause,
        explanation=entry.explanation,
        similarity=entry.similarity,
        row=None if entry.row is None else row_view(entry.row, hidden),
        test_row=None if entry.test_row is None else row_view(entry.test_row, hidden),
        test_set_id=entry.test_set_id,
        case_id=entry.case_id,
        kept_reason=entry.kept_reason,
        kept_by=entry.kept_by,
    )


OverlapNumbers = Annotated[list[int], Field(min_length=1, max_length=10_000)]


class KeepDatasetOverlaps(ContractModel):
    reason: Annotated[str, StringConstraints(max_length=2000)]
    numbers: OverlapNumbers | None = Field(default=None, description="Empty: all open ones")


class ReopenDatasetOverlaps(ContractModel):
    numbers: OverlapNumbers | None = Field(default=None, description="Empty: all of them")


class NewDatasetComparison(ContractModel):
    old_version_id: Id
    new_version_id: Id


class DatasetComparison(ContractModel):
    id: Id
    old_version_id: Id
    new_version_id: Id
    added: int
    removed: int
    changed: int
    unchanged: int
    order_changed: bool = Field(description="The same rows, in another order")
    milliseconds: int = Field(description="How long the comparison took")
    out_of_date: bool


def comparison_view(comparison: Comparison) -> DatasetComparison:
    return DatasetComparison(**asdict(comparison))


class DatasetRowChange(ContractModel):
    change: Change
    old: DatasetRowView | None
    new: DatasetRowView | None


def change_view(change: RowChange, hidden: frozenset[str]) -> DatasetRowChange:
    return DatasetRowChange(
        change=change.change,
        old=None if change.old is None else row_view(change.old, hidden),
        new=None if change.new is None else row_view(change.new, hidden),
    )


class NewDatasetExport(ContractModel):
    format: ExportFormat
    splits: list[Split] | None = None


class DatasetExportFile(ContractModel):
    split: Split
    name: str
    media_type: str
    digest: str
    size: int
    row_count: int


class DatasetExportView(ContractModel):
    version_id: Id
    format: ExportFormat
    files: list[DatasetExportFile]
    blind_rows_left_out: int


class DatasetPassageGroup(ContractModel):
    """The passages of one category, and how many of them have no row in this version."""

    category_id: str | None = Field(description="Empty for passages without a category")
    name: str | None
    passages: int
    without_rows: int


def group_view(group: PassageGroup) -> DatasetPassageGroup:
    return DatasetPassageGroup(**asdict(group))


class DatasetPairPreview(ContractModel):
    """What the teacher wrote for one passage."""

    chunk_id: str
    document_name: str
    heading: str | None
    text: str
    pairs: list[list[DatasetMessage]]
    failure: str | None = Field(description="Why there are no pairs, when something went wrong")


class DatasetEstimate(ContractModel):
    """What the whole run means, counted up from the calls of a preview.

    All but `steps` are empty when no call worked.
    """

    steps: int = Field(description="Passages or rows in the whole run")
    rows: int | None = Field(description="Rows that will probably come out of it")
    input_tokens: int | None
    output_tokens: int | None
    cost_micros: int | None = Field(description="Empty when the price of the model is not known")
    currency: str | None
    seconds: int | None = Field(description="As if one call came after the other")


class DatasetPreview(ContractModel):
    """A few passages with their pairs, and what that means for all of them."""

    passages: list[DatasetPairPreview]
    estimate: DatasetEstimate
    warnings: list[str]


def preview_view(preview: Preview) -> DatasetPreview:
    return DatasetPreview(
        passages=[
            DatasetPairPreview(
                chunk_id=p.chunk.id,
                document_name=p.chunk.document_name,
                heading=" › ".join(p.chunk.heading_path) or None,
                text=p.chunk.text,
                pairs=[message_views(row.messages) for row in p.pairs],
                failure=p.failure,
            )
            for p in preview.passages
        ],
        estimate=DatasetEstimate(**asdict(preview.estimate)),
        warnings=list(preview.warnings),
    )


class DatasetWorseAnswer(ContractModel):
    answer: str
    reason: str = Field(description="Why the better answer is better")
    mistake: Mistake | None


class DatasetWorseAnswers(ContractModel):
    """What the teacher wrote for one good answer."""

    row_id: Id
    messages: list[DatasetMessage] = Field(description="The question and the good answer")
    worse: list[DatasetWorseAnswer]
    failure: str | None = Field(description="Why there is none, when something went wrong")


class DatasetWorsePreview(ContractModel):
    """A few answers with the worse ones that the teacher wrote, and what that means for all."""

    answers: list[DatasetWorseAnswers]
    estimate: DatasetEstimate
    warnings: list[str]


def worse_view(preview: WorsePreview) -> DatasetWorsePreview:
    return DatasetWorsePreview(
        answers=[
            DatasetWorseAnswers(
                row_id=item.row.row_id,
                messages=message_views(item.row.messages),
                worse=[
                    DatasetWorseAnswer(
                        answer=answers.text_of(pair.rejected),
                        reason=(pair.preference and pair.preference.reason) or "",
                        mistake=pair.preference and pair.preference.mistake,
                    )
                    for pair in item.pairs
                ],
                failure=item.failure,
            )
            for item in preview.answers
        ],
        estimate=DatasetEstimate(**asdict(preview.estimate)),
        warnings=list(preview.warnings),
    )


class NewDatasetEditPairs(ContractModel):
    source_version_id: Id | None = Field(
        default=None, description="The version that was reviewed. Empty: this draft"
    )


class DatasetEditPairs(ContractModel):
    """What the edits of reviewers gave."""

    added: int
    other_question: int = Field(description="Edits that also changed the question")
    already_there: int = Field(description="Edits that are pairs in this draft already")


class DatasetPreferenceReport(ContractModel):
    """What the pairs of a version can teach. Lengths are characters without spaces."""

    pairs: int
    to_train: int = Field(description="On the training side, without those that say the same")
    alike: int = Field(description="Pairs whose two answers say the same")
    chosen_length: float = Field(description="Of the better answers, on average")
    rejected_length: float = Field(description="Of the worse answers, on average")
    longer: float = Field(description="0.2 means that the better answers are 20% longer")
    chosen_by: dict[RowOrigin, int] = Field(description="Who wrote the better answers")
    mistakes: dict[Mistake, int]
    harmful: int
    without_reason: int
    not_judged: int
    over_limit: int = Field(description="Left out, because the same question has enough pairs")
    most_per_prompt: int
    warnings: list[str]
    problem: str | None = Field(description="Why no training run can start with these pairs")
    next_step: str | None


def report_view(report: PreferenceReport) -> DatasetPreferenceReport:
    values = asdict(report) | {"longer": report.longer, "most_per_prompt": MOST_PER_PROMPT}
    del values["version_id"]
    return DatasetPreferenceReport(**values)


class DatasetRun(ContractModel):
    """Work with a model that goes on in the background."""

    id: Id
    version_id: str
    kind: RunKind
    state: RunState
    model_id: str
    prompt_version: str
    total: int = Field(description="Steps, for example one for each passage")
    done: int
    made: int
    empty: int = Field(description="Steps that rightly gave nothing, such as a thin passage")
    failed: int
    input_tokens: int
    output_tokens: int
    cost_micros: int
    currency: str | None
    unpriced_calls: int = Field(description="Calls whose price is not known. They are not in cost")
    seconds_left: int | None
    reason: str | None = Field(description="Why it paused or failed")
    next_step: str | None
    created_by: str
    created_at: UtcDatetime
    finished_at: UtcDatetime | None


def run_view(run: Run) -> DatasetRun:
    values = asdict(run)
    del values["settings"], values["milliseconds"]
    return DatasetRun(**values, seconds_left=run.seconds_left)


class DatasetModelPlace(ContractModel):
    """Where a model would run, before anything is sent to it."""

    needs: Needs
    detail: str
    next_step: str


class DatasetRunFailure(ContractModel):
    target: str
    reason: str


class DatasetCheckAccuracy(ContractModel):
    """How often the check agreed with the people who judged the same rows."""

    right: int
    wrong: int
    unsure: int
    passed_without_support: int
    failed_with_support: int


class DatasetSupportStatus(ContractModel):
    results: dict[CheckResult, int]
    waiting: int = Field(description="Rows that need a result before the version can be frozen")
    without_passage: int = Field(description="Rows that cite nothing, so nothing can be checked")
    only_for_judge: int = Field(
        description="Those of them that are pairs. A judge can compare their two answers"
    )
    rejected: int = Field(description="Rows that the check left out")
    accuracy: DatasetCheckAccuracy


def support_status_view(status: SupportStatus) -> DatasetSupportStatus:
    return DatasetSupportStatus(
        results=dict(status.results),
        waiting=status.waiting,
        without_passage=status.without_passage,
        only_for_judge=status.only_for_judge,
        rejected=status.rejected,
        accuracy=DatasetCheckAccuracy(**asdict(status.accuracy)),
    )


class DatasetSampleRow(ContractModel):
    """A row for a person to judge, without what the check found."""

    row_id: str
    question: str
    answer: str
    passages: list[str]


def sample_view(row: SampleRow) -> DatasetSampleRow:
    return DatasetSampleRow(**asdict(row))


class DatasetJudgement(ContractModel):
    supported: bool = Field(description="Whether the passages support the answer")


# What a version consists of


class DatasetCategory(ContractModel):
    name: str | None = Field(description="Empty for rows and passages without a category")
    category_id: str | None
    documents: int
    unused_documents: int = Field(description="Documents that no row of the version comes from")
    passages: int
    training_passages: int = Field(description="Passages that made-up rows can come from")
    rows: int = Field(description="Answers. Refusals and unanswered questions are not counted")
    made_up: int
    goal: int
    missing: int
    spare: int = Field(description="Made-up rows that the goal does not need")
    state: CategoryState


class DatasetMixCounts(ContractModel):
    rows: int
    made_up: int
    unanswered: int = Field(description="Questions whose answer is not in the documents")
    refusals: int
    made_up_in_test: int


class DatasetMixPlan(ContractModel):
    version: int
    settings: MixSettings
    created_by: str
    created_at: UtcDatetime | None = Field(description="Empty for what the app proposes")


class DatasetTestPermission(ContractModel):
    reason: str
    decided_by: str
    decided_at: UtcDatetime


class DatasetMix(ContractModel):
    """What a version should consist of, and what it consists of now."""

    plan: DatasetMixPlan
    counts: DatasetMixCounts
    categories: list[DatasetCategory]
    allowed: DatasetTestPermission | None = Field(
        description="A person allows made-up rows in the test data"
    )
    to_look_for_again: int = Field(
        description="Questions that were looked for before the documents changed"
    )
    warnings: list[str]


def plan_view(plan: MixPlan) -> DatasetMixPlan:
    return DatasetMixPlan(
        version=plan.version,
        settings=plan.settings,
        created_by=plan.created_by,
        created_at=plan.created_at,
    )


def mix_view(mix: Mix) -> DatasetMix:
    return DatasetMix(
        plan=plan_view(mix.plan),
        counts=DatasetMixCounts(**asdict(mix.counts)),
        categories=[
            DatasetCategory(
                name=c.name,
                category_id=c.category_id,
                documents=c.documents,
                unused_documents=c.unused_documents,
                passages=c.passages,
                training_passages=c.training_passages,
                rows=c.rows,
                made_up=c.made_up,
                goal=c.goal,
                missing=c.missing,
                spare=c.spare,
                state=c.state,
            )
            for c in mix.categories
        ],
        allowed=None if mix.allowed is None else DatasetTestPermission(**asdict(mix.allowed)),
        to_look_for_again=mix.to_look_for_again,
        warnings=list(mix.warnings),
    )


class DatasetTakeOut(ContractModel):
    """Which made-up rows to leave out. The least trusted ones go first."""

    category: Name | None = None
    count: Annotated[int, Field(ge=1)] | None = Field(default=None, description="Empty: all")
    only_test: bool = Field(default=False, description="Only those in the test data")


class DatasetTestDecision(ContractModel):
    reason: Reason | None = Field(
        description="Why made-up rows may be in the test data. Empty: they may not"
    )


class DatasetRefusalTopicPreview(ContractModel):
    topic: str
    answer: str = Field(description="What the model says to each of these messages")
    messages: list[str]
    failure: str | None


class DatasetRefusalPreview(ContractModel):
    topics: list[DatasetRefusalTopicPreview]
    examples: int = Field(description="Rows that the examples of the list give")
    estimate: DatasetEstimate | None = Field(description="Empty when no teacher was asked")
    warnings: list[str]


def refusal_preview_view(preview: RefusalPreview) -> DatasetRefusalPreview:
    return DatasetRefusalPreview(
        topics=[
            DatasetRefusalTopicPreview(
                topic=t.topic, answer=t.answer, messages=list(t.messages), failure=t.failure
            )
            for t in preview.topics
        ],
        examples=preview.examples,
        estimate=None if preview.estimate is None else DatasetEstimate(**asdict(preview.estimate)),
        warnings=list(preview.warnings),
    )


class DatasetRefusalResult(ContractModel):
    added: int = Field(description="Rows from the examples of the list")
    run: DatasetRun | None = Field(description="The run of the teacher, when there is one")


def refusal_result_view(result: RefusalResult) -> DatasetRefusalResult:
    return DatasetRefusalResult(
        added=result.added, run=None if result.run is None else run_view(result.run)
    )


# Files that come in and go out


class NewDatasetPackage(ContractModel):
    format: ExportFormat


class DatasetFile(ContractModel):
    """A stored file. Download an exported one with `GET /exports/{digest}`."""

    digest: str
    name: str
    size: int


def file_view(file: StoredFile) -> DatasetFile:
    return DatasetFile(**asdict(file))


Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class DatasetFileQuestion(ContractModel):
    settings: ImportSettings
    project_id: Id | None = None
    line_id: Id | None = None


class NewDatasetImport(ContractModel):
    digest: Digest
    name: Annotated[str, StringConstraints(min_length=1, max_length=400)]
    settings: ImportSettings


class DatasetSampleRecord(ContractModel):
    """One record of a file, as the import would read it."""

    place: int = Field(description="The line, or the row number in a Parquet file")
    excerpt: str
    shape: Shape | None = Field(description="Empty when the format is not known")
    problem: str | None = Field(description="Why it would be left out")
    notes: list[str]
    messages: list[DatasetMessage]
    chosen: list[DatasetMessage]
    rejected: list[DatasetMessage]
    category: str | None


class DatasetFileModel(ContractModel):
    """A model that the file names as the writer of rows."""

    model_id: str
    refused: str | None = Field(description="Why the licence gate says no. Empty when it says yes")


class DatasetFilePreview(ContractModel):
    container: Container
    encoding: str | None
    encoding_guessed: bool
    looked_at: int = Field(description="Records behind the counts. The rest was not read yet")
    skipped: int
    shapes: dict[Shape, int]
    ignored: dict[str, int] = Field(description="Fields that no row keeps")
    columns: list[str] = Field(
        description="Fields of the records whose format is not known. Say in `columns` of the "
        "settings what they hold"
    )
    suggested: ColumnMap | None
    unknown_roles: list[str]
    models: list[DatasetFileModel]
    records: list[DatasetSampleRecord]


def look_view(look: Look) -> DatasetFilePreview:
    records = []
    for record in look.records:
        found, row = record.reading, record.reading.row
        records.append(
            DatasetSampleRecord(
                place=record.place,
                excerpt=record.excerpt,
                shape=found.shape,
                problem=found.problem,
                notes=list(found.notes),
                messages=message_views(row.messages if row else ()),
                chosen=message_views(row.chosen if row else ()),
                rejected=message_views(row.rejected if row else ()),
                category=row.category if row else None,
            )
        )
    return DatasetFilePreview(
        container=look.layout.container,
        encoding=look.layout.encoding,
        encoding_guessed=look.layout.encoding_guessed,
        looked_at=look.looked_at,
        skipped=look.skipped,
        shapes=dict(look.shapes),
        ignored=dict(look.ignored),
        columns=list(look.columns),
        suggested=look.suggested,
        unknown_roles=list(look.unknown_roles),
        models=[DatasetFileModel(model_id=k, refused=v) for k, v in look.models.items()],
        records=records,
    )


class DatasetImport(ContractModel):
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
    skipped: int = Field(description="Records that were left out. The notes say why")
    noted: int = Field(description="Rows that came in and lost something. The notes say what")
    ignored: dict[str, int]
    shapes: dict[str, int]
    created_by: str
    created_at: UtcDatetime
    finished_at: UtcDatetime | None


def import_view(item: Import) -> DatasetImport:
    return DatasetImport(
        **{name: getattr(item, name) for name in DatasetImport.model_fields if name != "file"},
        file=file_view(item.file),
    )


class DatasetImportNote(ContractModel):
    number: int
    place: int
    skipped: bool
    reason: str
    excerpt: str


# Review


class NewDatasetRubric(ContractModel):
    project_id: Id
    line_id: Id | None = None
    points: list[Point] = Field(min_length=1, max_length=9)


class DatasetRubric(ContractModel):
    version: int
    points: list[str]
    created_by: str
    created_at: UtcDatetime | None


class DatasetReviewItem(ContractModel):
    row_id: str
    state: ReviewItemState
    old_rubric: bool


class DatasetReviewSample(ContractModel):
    id: str
    method: ReviewMethod
    created_by: str
    created_at: UtcDatetime
    items: list[DatasetReviewItem]


class DatasetShare(ContractModel):
    """The share of rows that were accepted as they were written."""

    accepted: int
    reviewed: int
    rows: int = Field(description="All rows that the sample stands for")
    share: float | None
    low: float | None = Field(description="The true share lies between `low` and `high`, at 95 %")
    high: float | None
    needed: int = Field(description="How many more rows are needed to say something about all rows")


class DatasetCategoryShare(DatasetShare):
    category: str | None


class DatasetReviewHint(ContractModel):
    """The last rows were all accepted, each within a few seconds."""

    rows: int
    seconds: float


class DatasetReview(ContractModel):
    rubric: DatasetRubric
    sample: DatasetReviewSample | None = Field(description="The one to go on with")
    whole: DatasetShare | None = Field(
        description="Empty without a random or balanced sample. Doubtful rows do not count"
    )
    categories: list[DatasetCategoryShare]
    decisions: dict[ReviewDecision, int]
    old_rubric: int = Field(description="Decisions that were made with an older rubric")
    edited_waiting: int
    edited_rejected: int
    seconds: float | None = Field(description="Average time for each decision")
    hint: DatasetReviewHint | None


def rubric_view(rubric: Rubric) -> DatasetRubric:
    return DatasetRubric(
        version=rubric.version,
        points=list(rubric.points),
        created_by=rubric.created_by,
        created_at=rubric.created_at,
    )


def review_sample_view(sample: Sample) -> DatasetReviewSample:
    return DatasetReviewSample(
        id=sample.id,
        method=sample.method,
        created_by=sample.created_by,
        created_at=sample.created_at,
        items=[DatasetReviewItem(**asdict(item)) for item in sample.items],
    )


def review_view(status: ReviewStatus) -> DatasetReview:
    return DatasetReview(
        rubric=rubric_view(status.rubric),
        sample=None if status.sample is None else review_sample_view(status.sample),
        whole=None if status.whole is None else DatasetShare(**asdict(status.whole)),
        categories=[
            DatasetCategoryShare(category=category, **asdict(share))
            for category, share in status.categories.items()
        ],
        decisions=dict(status.decisions),
        old_rubric=status.old_rubric,
        edited_waiting=status.edited_waiting,
        edited_rejected=status.edited_rejected,
        seconds=status.seconds,
        hint=None if status.hint is None else DatasetReviewHint(**asdict(status.hint)),
    )


class NewDatasetDecision(NewDecision):
    """The new text is only there for the decision `edit`."""

    messages: list[DatasetMessage] | None = None
    chosen: list[DatasetMessage] | None = None
    rejected: list[DatasetMessage] | None = None
    reason: Reason | None = Field(
        default=None, description="For a pair: why its better answer is better"
    )


class DatasetDecisionResult(ContractModel):
    hint: DatasetReviewHint | None


def messages_of(messages: list[DatasetMessage] | None) -> tuple[Message, ...] | None:
    return None if messages is None else tuple(m.to_contract() for m in messages)


# Several experts


class DatasetExpert(ContractModel):
    id: str
    name: str
    email: str | None = Field(description="To tell two people with the same name apart")


class DatasetSharedPlan(ContractModel):
    plan: SharedPlan | None = Field(description="Empty while several experts do not review here")
    version: int
    created_by: str | None
    created_at: UtcDatetime | None
    people: list[DatasetExpert] = Field(
        description="Everybody who may review in this project. Empty in the desktop app"
    )


class NewDatasetSharedPlan(ContractModel):
    project_id: Id
    line_id: Id | None = None
    plan: SharedPlan | None = Field(description="Empty switches the review by several experts off")


class DatasetAgreement(ContractModel):
    """How much the experts agree, from the rows that all of them have judged."""

    rows: int
    answers: int
    same: int = Field(description="Rows about which everybody said the same")
    alpha: float | None = Field(
        description="Krippendorff's alpha: 1 means that they always agree, 0 that they agree as "
        "often as people who guess. Empty when nobody ever gave another answer"
    )
    lopsided: bool = Field(description="Nearly all answers are the same one, so alpha can mislead")


class DatasetSharedCategory(ContractModel):
    category: str | None
    state: AgreementState
    rows: int
    sample: int
    waiting: int = Field(description="Answers that are missing")
    late: int
    nobody: int = Field(description="Answers that nobody was found for")
    disputed: int = Field(description="Rows that wait for a third person")
    agreement: DatasetAgreement
    few: bool = Field(description="So few rows that one answer changes alpha a lot")
    started_at: UtcDatetime | None
    from_version: int | None = Field(description="The earlier version whose review counts here")
    earlier: list[DatasetAgreement] = Field(
        description="The agreement with earlier rubrics, the oldest first"
    )
    allowed_reason: str | None
    allowed_by: str | None
    allowed_at: UtcDatetime | None


class DatasetExpertProgress(ContractModel):
    name: str
    open: int
    late: int
    answered: int
    due_at: UtcDatetime | None


class DatasetUnclearPoint(ContractModel):
    """A point of the rubric that experts saw differently in the same row."""

    point: int
    text: str
    split: int = Field(description="Rows in which only some of them found it not met")
    named: int = Field(description="Rows in which somebody found it not met")
    rows: list[str] = Field(description="Some of these rows")


class DatasetSharedReview(ContractModel):
    plan: SharedPlan | None
    categories: list[DatasetSharedCategory]
    without_plan: list[str | None]
    experts: list[DatasetExpertProgress]
    unclear: list[DatasetUnclearPoint]
    old_rubric: bool = Field(description="The rubric was changed after this round")


class NewDatasetSharedRound(ContractModel):
    categories: list[str | None] | None = Field(
        default=None, max_length=200, description="Empty for all categories of the plan"
    )


class DatasetSharedRound(ContractModel):
    rows: int
    passed_over: int = Field(description="Rows that too few experts may judge")


class NewDatasetSharedPermit(ContractModel):
    category: str | None
    reason: Reason


class DatasetSharedTask(ContractModel):
    row_id: str
    decides: bool = Field(description="The experts disagree, and this person decides")
    due_at: UtcDatetime | None
    late: bool


class DatasetSharedTasks(ContractModel):
    tasks: list[DatasetSharedTask]
    answered: int


class DatasetSharedAnswer(ContractModel):
    """What one expert said. No name, so that the reasons count."""

    decision: ReviewDecision
    points: list[str]
    comment: str


class DatasetSharedRow(ContractModel):
    task: DatasetSharedTask
    details: DatasetRowDetails
    rubric: DatasetRubric
    answers: list[DatasetSharedAnswer] = Field(
        description="Only for the person who decides, after all experts have answered"
    )


class DatasetSharedWork(ContractModel):
    """A draft in which rows wait for the person who asks."""

    version_id: str
    dataset_name: str
    number: int
    open: int
    late: int
    to_decide: int
    due_at: UtcDatetime | None


def shared_plan_view(view: PlanView) -> DatasetSharedPlan:
    return DatasetSharedPlan(
        plan=view.plan,
        version=view.version,
        created_by=view.created_by,
        created_at=view.created_at,
        people=[DatasetExpert(id=p.id, name=p.name, email=p.email) for p in view.people],
    )


def agreement_view(found: Agreement) -> DatasetAgreement:
    return DatasetAgreement(
        rows=found.rows,
        answers=found.answers,
        same=found.same,
        alpha=found.alpha,
        lopsided=found.lopsided,
    )


def shared_review_view(status: SharedStatus) -> DatasetSharedReview:
    return DatasetSharedReview(
        plan=status.plan,
        categories=[
            DatasetSharedCategory(
                category=it.category,
                state=it.state,
                rows=it.rows,
                sample=it.sample,
                waiting=it.waiting,
                late=it.late,
                nobody=it.nobody,
                disputed=it.disputed,
                agreement=agreement_view(it.agreement),
                few=it.few,
                started_at=it.started_at,
                from_version=it.from_version,
                earlier=[agreement_view(one) for one in it.earlier],
                allowed_reason=it.allowed_reason,
                allowed_by=it.allowed_by,
                allowed_at=it.allowed_at,
            )
            for it in status.categories
        ],
        without_plan=list(status.without_plan),
        experts=[DatasetExpertProgress(**asdict(it)) for it in status.experts],
        unclear=[
            DatasetUnclearPoint(
                point=it.found.point,
                text=it.text,
                split=it.found.split,
                named=it.found.named,
                rows=list(it.found.rows),
            )
            for it in status.unclear
        ],
        old_rubric=status.old_rubric,
    )


def shared_row_view(found: MyRow, hidden: frozenset[str]) -> DatasetSharedRow:
    return DatasetSharedRow(
        task=DatasetSharedTask(**asdict(found.task)),
        details=details_view(found.details, hidden),
        rubric=rubric_view(found.rubric),
        answers=[
            DatasetSharedAnswer(decision=it.decision, points=list(it.points), comment=it.comment)
            for it in found.answers
        ],
    )


# Who may see the documents, and who can call the models


class DatasetParty(ContractModel):
    """A person, a group or everybody."""

    kind: PartyKind
    name: Annotated[str, StringConstraints(min_length=1, max_length=300, strip_whitespace=True)]
    login: Annotated[str, StringConstraints(max_length=300, strip_whitespace=True)] | None = Field(
        default=None,
        description="The email address of a person, or the ID or name of a group at the login service",
    )

    def to_contract(self) -> Party:
        return Party(kind=self.kind, name=self.name, login=self.login)


def party_view(party: Party) -> DatasetParty:
    return DatasetParty(kind=party.kind, name=party.name, login=party.login)


class DatasetAudienceLimit(ContractModel):
    """One list of people and groups that narrows the audience."""

    parties: list[DatasetParty] = Field(description="Empty: only the people of the project")
    is_unknown: bool = Field(description="Nobody knows who may see these documents")
    without_login: list[str] = Field(description="Names that the app cannot match with a login")
    documents: list[str]
    document_count: int


class DatasetAudience(ContractModel):
    """Who may see every document behind a version."""

    known: bool
    everyone: bool
    outside_too: bool
    is_empty: bool = Field(description="Nobody besides the people of the project")
    groups: list[str]
    people: list[str]
    people_count: int | None = Field(description="Empty when a source does not name the members")
    limits: list[DatasetAudienceLimit]
    limit_count: int
    limited_by: list[str]
    document_count: int
    unknown_count: int
    rows_without_document: int
    computed_at: UtcDatetime


def audience_view(report: AudienceReport) -> DatasetAudience:
    audience = report.audience
    return DatasetAudience(
        known=audience.known,
        everyone=audience.everyone,
        outside_too=audience.outside_too,
        is_empty=audience.is_empty,
        groups=list(audience.groups),
        people=list(audience.people),
        people_count=report.people_count,
        limits=[
            DatasetAudienceLimit(
                parties=[party_view(party) for party in limit.parties],
                is_unknown=limit.is_unknown,
                without_login=list(limit.without_login),
                documents=list(limit.documents),
                document_count=limit.document_count,
            )
            for limit in report.limits
        ],
        limit_count=report.limit_count,
        limited_by=list(audience.limited_by),
        document_count=report.document_count,
        unknown_count=report.unknown_count,
        rows_without_document=report.rows_without_document,
        computed_at=audience.computed_at,
    )


class DatasetAudienceGap(ContractModel):
    party: DatasetParty
    documents: list[str]
    document_count: int
    override_id: Id | None


def gap_view(gap: AudienceGap) -> DatasetAudienceGap:
    return DatasetAudienceGap(
        party=party_view(gap.party),
        documents=list(gap.documents),
        document_count=gap.document_count,
        override_id=gap.override_id,
    )


class DatasetAudienceCheck(ContractModel):
    """May the people who can call the models of a line see everything behind this version?"""

    allowed: bool
    reasons: list[str]
    next_step: str | None
    is_stated: bool = Field(description="False when nobody has said who can call the models")
    gaps: list[DatasetAudienceGap]
    narrowed: list[str] = Field(
        description="Documents that somebody may not see any more since the freeze"
    )


def audience_check_view(check: AudienceCheck) -> DatasetAudienceCheck:
    return DatasetAudienceCheck(
        allowed=check.allowed,
        reasons=list(check.reasons),
        next_step=check.next_step,
        is_stated=check.is_stated,
        gaps=[gap_view(gap) for gap in check.gaps],
        narrowed=list(check.narrowed),
    )


class DatasetOverride(ContractModel):
    """A person allowed that people can call a model although they may not see all of its documents."""

    id: Id
    version_id: Id
    reason: str
    allowed: list[DatasetAudienceGap]
    made_by: str
    made_at: UtcDatetime
    ended_by: str | None
    ended_at: UtcDatetime | None


def override_view(override: Override) -> DatasetOverride:
    return DatasetOverride(
        id=override.id,
        version_id=override.version_id,
        reason=override.reason,
        allowed=[gap_view(gap) for gap in override.allowed],
        made_by=override.made_by,
        made_at=override.made_at,
        ended_by=override.ended_by,
        ended_at=override.ended_at,
    )


class DatasetCallers(ContractModel):
    """Who can call the models of a line."""

    parties: list[DatasetParty]
    said_by: str | None
    said_at: UtcDatetime | None
    overrides: list[DatasetOverride]


def callers_view(callers: Callers, overrides: Sequence[Override]) -> DatasetCallers:
    return DatasetCallers(
        parties=[party_view(party) for party in callers.parties],
        said_by=callers.said_by,
        said_at=callers.said_at,
        overrides=[override_view(one) for one in overrides],
    )


class NewDatasetCallers(ContractModel):
    parties: list[DatasetParty] = Field(min_length=1, max_length=MOST_CALLERS)
    reason: Annotated[str, StringConstraints(max_length=2000, strip_whitespace=True)] | None = (
        Field(
            default=None,
            description="Needed when a live model learned from documents that they may not see",
        )
    )


class NewDatasetOverride(ContractModel):
    line_id: Id
    reason: Annotated[str, StringConstraints(min_length=1, max_length=2000, strip_whitespace=True)]


# Tokens

MOST_TOKENS = 5000


class DatasetToken(ContractModel):
    text: str = Field(description="Empty when the token is only a part of the character before it")
    counts: bool = Field(description="The model learns to write this token")
    mark: bool = Field(description="A sign of the model, for example the end of an answer")


class DatasetTokenPart(ContractModel):
    """A stretch of tokens that count, usually one answer. `end` is the first token behind it."""

    start: int
    end: int


class DatasetTokenSide(ContractModel):
    """One text that the model reads. A pair has a better and a worse one."""

    name: Literal["conversation", "chosen", "rejected", "text"]
    count: int
    counted: int
    parts: list[DatasetTokenPart]
    tokens: list[DatasetToken] = Field(description="From `skip` on, at most `limit`")


class DatasetTokenPreview(ContractModel):
    """A row as the training gives it to the model."""

    form: Form
    fate: Fate = Field(description="What the length limit does to the row")
    max_length: int
    reason: str | None = Field(description="Why the training leaves the row out")
    findings: list[Finding]
    marks_twice: list[str]
    added_by_template: str | None = Field(
        description="Words that the chat template writes before the first message by itself"
    )
    exact: bool = Field(description="False when the training can mark a token more or less")
    why_not_exact: str | None
    sides: list[DatasetTokenSide]


def token_preview_view(look: TokenLook, skip: int, limit: int) -> DatasetTokenPreview:
    preview = look.preview
    return DatasetTokenPreview(
        form=preview.form,
        fate=preview.fate,
        max_length=preview.limit,
        reason=preview.reason,
        findings=list(preview.findings),
        marks_twice=list(preview.twice),
        added_by_template=preview.added,
        exact=look.exact,
        why_not_exact=look.why_not,
        sides=[
            DatasetTokenSide(
                name=side.name,
                count=len(side.tokens),
                counted=sum(end - start for start, end in side.parts),
                parts=[DatasetTokenPart(start=start, end=end) for start, end in side.parts],
                tokens=[
                    DatasetToken(text=token.text, counts=token.counts, mark=token.is_mark)
                    for token in side.tokens[skip : skip + limit]
                ],
            )
            for side in preview.sides
        ],
    )


class NewDatasetTokenCount(ContractModel):
    model_id: str = Field(min_length=1, max_length=300)
    max_length: int = Field(default=DEFAULT_LIMIT, ge=8, le=1_048_576)


class DatasetTokenProblem(ContractModel):
    row_id: Id
    reason: str


class DatasetTokenTotals(ContractModel):
    """The numbers that the log of a training shows for the rows of one form."""

    form: Form
    train_rows: int
    validation_rows: int
    cut_rows: int
    dropped_rows: int = Field(description="Nothing in them counts, so nobody learns from them")
    split_rows: int = Field(description="Plain texts that became several rows")
    longest_tokens: int
    total_tokens: int
    answer_tokens: int = Field(description="Only these count")
    only_last_answer: int = Field(
        description="Conversations in which earlier answers do not count, because of the template"
    )
    marks_twice: int
    dropped: list[DatasetTokenProblem] = Field(description="The first 50")
    twice: list[Id] = Field(description="The first 50 rows with a start or end mark twice in a row")


class DatasetTokenCount(ContractModel):
    max_length: int
    rows: int = Field(description="Rows to train and to validate with")
    job_id: Id | None = Field(description="None when nobody has counted yet")
    state: JobState | None
    percent: int | None
    detail: str | None = Field(description="Why the count failed")
    next_step: str | None
    is_current: bool = Field(description="False when the draft or the model changed since")
    counted_at: UtcDatetime | None
    totals: list[DatasetTokenTotals]


def token_count_view(count: Count, max_length: int) -> DatasetTokenCount:
    job = count.job
    return DatasetTokenCount(
        max_length=max_length,
        rows=count.rows,
        job_id=None if job is None else job.id,
        state=None if job is None else job.state,
        percent=None if job is None or not job.total else 100 * (job.done or 0) // job.total,
        detail=None if job is None else job.reason,
        next_step=None if job is None else job.next_step,
        is_current=count.is_current,
        counted_at=None if job is None else job.finished_at,
        totals=[
            DatasetTokenTotals(
                form=form,
                dropped=[
                    DatasetTokenProblem(row_id=row_id, reason=reason)
                    for row_id, reason in totals.dropped
                ],
                **{key: value for key, value in asdict(totals).items() if key != "dropped"},
            )
            for form, totals in count.totals.items()
        ],
    )

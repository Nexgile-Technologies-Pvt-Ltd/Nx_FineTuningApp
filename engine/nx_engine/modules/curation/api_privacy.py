"""Routes for personal data and secrets, below `/api/v1/curation/privacy`."""

from __future__ import annotations

from collections.abc import Container
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import Sources
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from . import originals
from .api_shared import CurationProject, CurationRun, logs, run_info, service
from .models import MeasurementRow, SampleRow, ScreeningRow
from .privacy.detect import try_pattern
from .privacy.languages import SUPPORTED
from .privacy.languages import title as language_title
from .privacy.measure import Mark, wilson
from .privacy.redact import label_of
from .privacy.rules import (
    MAX_PATTERN_LENGTH,
    CustomPattern,
    PrivacyAction,
    PrivacyRules,
    RuleError,
    UnsupportedLanguage,
    title_of,
)
from .privacy.structure import COVERAGE
from .privacy.types import LANGUAGE_BOUND, DataType
from .runs import RunKind
from .samples import MAX_MARKS
from .screening import (
    UNSUPPORTED_LANGUAGE,
    PrivacyStatus,
    ProjectRules,
    RuleNotValidError,
    findings_of,
    read_rules,
)

router = APIRouter()

#: Characters of a document in one answer.
VIEW_LENGTH = 20_000

ProjectId = Annotated[str, Query(min_length=1)]


# What goes over the wire


class PrivacyPattern(ContractModel):
    """Find a value by its form. The pattern uses the RE2 syntax."""

    name: str = Field(max_length=100)
    pattern: str = Field(max_length=MAX_PATTERN_LENGTH)
    ignore_case: bool = False


class PrivacyWordList(ContractModel):
    """Find words of a list, such as the names of all employees."""

    name: str = Field(max_length=100)
    words: list[str]
    type: str = ""
    """The type to report. Empty makes a type of its own."""


class PrivacyException(ContractModel):
    """A value that is no personal data here, such as a product named after a person."""

    text: str = Field(max_length=500)
    type: str | None = None
    """Only for this type. Empty means for every type."""


class PrivacyRulesModel(ContractModel):
    actions: dict[str, PrivacyAction] = Field(default_factory=dict)
    """What to do with each type. A type that is missing here gets `default_action`."""
    default_action: PrivacyAction = PrivacyAction.LABEL
    patterns: list[PrivacyPattern] = Field(default_factory=list, max_length=200)
    word_lists: list[PrivacyWordList] = Field(default_factory=list, max_length=50)
    exceptions: list[PrivacyException] = Field(default_factory=list, max_length=5000)
    unsupported_language: UnsupportedLanguage = UnsupportedLanguage.HOLD


class PrivacyTypeInfo(ContractModel):
    type: str
    title: str
    action: PrivacyAction
    built_in: bool
    needs_language: bool
    """Found only in the supported languages."""


class PrivacyLanguage(ContractModel):
    code: str
    title: str


class PrivacyCoverage(ContractModel):
    place: str
    covered: bool
    note: str


class PrivacyRulesInfo(ContractModel):
    number: int
    """Counts the versions of these rules. 0 means the rules that come with the app."""
    version: str
    rules: PrivacyRulesModel
    types: list[PrivacyTypeInfo]
    supported_languages: list[PrivacyLanguage]
    coverage: list[PrivacyCoverage]


class PrivacyRulesChange(ContractModel):
    project_id: str = Field(min_length=1)
    based_on: int = Field(ge=0)
    """The `number` of the rules that were changed."""
    rules: PrivacyRulesModel


class PrivacyPatternTrial(ContractModel):
    pattern: PrivacyPattern
    sample: str = Field(max_length=20_000)


class TextSegment(ContractModel):
    """A piece of text. Found values have a type and what stands in their place."""

    text: str
    type: str | None = None
    title: str | None = None
    replacement: str | None = None
    """What later steps see. `null` in a found value means that it stays in the text."""


class PrivacyPatternResult(ContractModel):
    count: int
    segments: list[TextSegment]


class PrivacyTypeCount(ContractModel):
    type: str
    title: str
    values: int
    documents: int


class PrivacyLanguageCount(ContractModel):
    code: str
    title: str
    documents: int


class PrivacySummary(ContractModel):
    checked: int
    """Documents that were checked with the rules of today."""
    outdated: int
    """Documents that were only checked with older rules."""
    nothing_found: int
    redacted: int
    held: int
    released: int
    by_type: list[PrivacyTypeCount]
    unchecked_languages: list[PrivacyLanguageCount]
    """Languages in which names, addresses and similar values are not found."""
    run: CurationRun | None


class CheckedDocument(ContractModel):
    document_id: Id
    name: str
    folder: str
    document_version: int
    status: PrivacyStatus
    kept_out_by_a_person: bool
    hold_reasons: list[str]
    hold_reason_titles: list[str]
    counts: list[PrivacyTypeCount]
    languages: list[PrivacyLanguage]
    unchecked_languages: list[PrivacyLanguage]
    outdated: bool
    checked_at: UtcDatetime
    original_deleted: bool
    """The user deleted the original. Only chunks that were cut before are left."""


class CheckedDocumentText(ContractModel):
    document: CheckedDocument
    segments: list[TextSegment]
    """Empty when the original was deleted."""
    next_start: int | None
    """Pass this as `start` for the next part of the text."""


class PrivacyOriginals(ContractModel):
    kept: int
    """Documents whose original is kept, encrypted and apart from the redacted chunks."""
    finished: int
    """Kept originals whose redacted chunks are up to date. These can be deleted together."""
    deleted: int
    run: CurationRun | None


class PrivacyRelease(ContractModel):
    hold_reasons: list[str]
    """The reasons that the person saw. A new reason needs a new look."""


class NewPrivacySamples(ContractModel):
    project_id: str = Field(min_length=1)
    count: int = Field(default=10, ge=1, le=100)


class PrivacyMark(ContractModel):
    """A value, as positions in the text of the sample. Positions count characters
    (Unicode code points), and an emoji counts as one."""

    start: int = Field(ge=0)
    end: int = Field(ge=1)
    type: str


class PrivacySample(ContractModel):
    id: Id
    project_id: str
    document_id: Id
    document_name: str
    language: PrivacyLanguage
    mark_count: int
    finished_at: UtcDatetime | None
    created_at: UtcDatetime


class PrivacySampleText(ContractModel):
    sample: PrivacySample
    text: str
    marks: list[PrivacyMark]


class PrivacyMarksChange(ContractModel):
    marks: list[PrivacyMark] = Field(max_length=MAX_MARKS)
    finished: bool = False
    """True when every value in the text is marked. Only finished samples count."""


class RecallRow(ContractModel):
    type: str
    title: str
    language: PrivacyLanguage | None
    """`null` for all languages together."""
    marked: int
    found: int
    found_as_other_type: int
    recall: float | None
    """Share of the marked values that were found. `null` means "not measured"."""
    recall_low: float | None
    recall_high: float | None
    """The 95% interval. It is wide when the sample is small."""
    false_hits: int
    samples: int


class PrivacySampleComparison(ContractModel):
    """What the rules missed in one sample, and what they took by mistake."""

    sample_id: Id
    missed: list[PrivacyMark]
    false_hits: list[PrivacyMark]


class PrivacyMeasurement(ContractModel):
    id: Id
    created_at: UtcDatetime
    outdated: bool
    """The rules changed after this was measured."""
    samples: int
    marks: int
    results: list[RecallRow]
    comparisons: list[PrivacySampleComparison]


# Rules


@router.get("/rules")
def get_rules(project_id: ProjectId) -> PrivacyRulesInfo:
    """The rules of a project, the types they can find, and what is not covered."""
    return _rules_info(service().screening.rules(project_id))


@router.put("/rules")
def change_rules(body: PrivacyRulesChange) -> PrivacyRulesInfo:
    """Save a new version of the rules. Documents are checked again with the next check."""
    rules = read_rules(body.rules.model_dump(mode="json"))
    return _rules_info(service().screening.save_rules(body.project_id, rules, body.based_on))


@router.post("/rules/try")
def try_rule(body: PrivacyPatternTrial) -> PrivacyPatternResult:
    """Try a pattern on a text before it is saved. Nothing is kept."""
    rule = CustomPattern(body.pattern.name, body.pattern.pattern, body.pattern.ignore_case)
    try:
        matches = try_pattern(rule, body.sample)
    except RuleError as error:
        raise RuleNotValidError(error.detail, next_step=error.next_step) from error
    segments, position = [], 0
    for start, end in matches:
        if start > position:
            segments.append(TextSegment(text=body.sample[position:start]))
        segments.append(
            TextSegment(text=body.sample[start:end], type=f"custom:{rule.name}", title=rule.name)
        )
        position = end
    if position < len(body.sample):
        segments.append(TextSegment(text=body.sample[position:]))
    return PrivacyPatternResult(count=len(matches), segments=segments)


# Checked documents


@router.post("/checks", status_code=202)
def start_check(body: CurationProject) -> CurationRun:
    """Look for personal data in every document that has no result yet."""
    return run_info(service().runs.start(RunKind.PRIVACY, body.project_id))


@router.get("/summary")
def get_summary(project_id: ProjectId) -> PrivacySummary:
    """What was found so far, and what waits for a person."""
    totals = service().screening.totals(project_id)
    run = service().runs.latest(RunKind.PRIVACY, project_id)
    return PrivacySummary(
        checked=sum(totals.by_status.values()),
        outdated=totals.outdated,
        nothing_found=totals.by_status.get(PrivacyStatus.NOTHING_FOUND, 0),
        redacted=totals.by_status.get(PrivacyStatus.REDACTED, 0),
        held=totals.by_status.get(PrivacyStatus.HELD, 0),
        released=totals.by_status.get(PrivacyStatus.RELEASED, 0),
        by_type=[
            PrivacyTypeCount(type=type, title=title_of(type), values=values, documents=documents)
            for type, (values, documents) in sorted(
                totals.by_type.items(), key=lambda entry: (-entry[1][0], entry[0])
            )
        ],
        unchecked_languages=[
            PrivacyLanguageCount(code=code, title=language_title(code), documents=count)
            for code, count in sorted(totals.unchecked_languages.items())
        ],
        run=None if run is None else run_info(run),
    )


@router.get("/documents")
def list_documents(
    project_id: ProjectId,
    page: PageQuery,
    status: PrivacyStatus | None = None,
    type: str | None = None,
) -> Page[CheckedDocument]:
    """The checked documents, for example those on hold."""
    screening = service().screening
    found = screening.list(project_id, page, status=status, type=type)
    version = screening.rules(project_id).rules.version
    without_text = originals.without_text(project_id, [row.document_id for row in found.items])
    return Page(
        items=[_checked(row, version, without_text) for row in found.items],
        next_cursor=found.next_cursor,
    )


@router.get("/documents/{document_id}")
def get_document(document_id: Id, start: Annotated[int, Query(ge=0)] = 0) -> CheckedDocumentText:
    """The original text with every find, for the person who decides about it."""
    screening = service().screening
    row = screening.current(document_id)
    rules = screening.rules(row.project_id).rules
    without_text = originals.without_text(row.project_id, [document_id])
    if without_text:
        document = _checked(row, rules.version, without_text)
        return CheckedDocumentText(document=document, segments=[], next_start=None)
    text = registry.get(Sources).get_text(document_id, version=row.document_version).text
    registry.get(Security).audit.record_read(
        "document", document_id, {"reason": "privacy_review"}, project_id=row.project_id
    )
    end = min(len(text), start + VIEW_LENGTH)
    segments: list[TextSegment] = []
    position = start
    for item in findings_of(row):
        if item.end <= start:
            continue
        if item.start >= end:
            break
        end = max(end, item.end)  # never cut a value in two
        if item.start > position:
            segments.append(TextSegment(text=text[position : item.start]))
        segments.append(
            TextSegment(
                text=text[max(item.start, start) : item.end],
                type=item.type,
                title=title_of(item.type),
                replacement=_replacement(item.type, rules),
            )
        )
        position = item.end
    if position < end:
        segments.append(TextSegment(text=text[position:end]))
    return CheckedDocumentText(
        document=_checked(row, rules.version),
        segments=segments,
        next_start=end if end < len(text) else None,
    )


@router.post("/documents/{document_id}/release")
def release_document(document_id: Id, body: PrivacyRelease) -> CheckedDocument:
    """Let a document on hold go on. Its found values stay redacted."""
    screening = service().screening
    row = screening.decide(document_id, release=True, seen=body.hold_reasons)
    return _checked(row, screening.rules(row.project_id).rules.version)


@router.post("/documents/{document_id}/hold")
def hold_document(document_id: Id) -> CheckedDocument:
    """Keep a document out of training, also its later versions."""
    screening = service().screening
    row = screening.decide(document_id, release=False, seen=())
    return _checked(row, screening.rules(row.project_id).rules.version)


# Originals


@router.get("/originals")
def get_originals(project_id: ProjectId) -> PrivacyOriginals:
    """How many originals are kept, and how many of them are not needed any more."""
    state = service().originals.state(project_id)
    run = service().runs.latest(RunKind.ORIGINALS, project_id)
    return PrivacyOriginals(
        kept=state.kept,
        finished=state.finished,
        deleted=state.deleted,
        run=None if run is None else run_info(run),
    )


@router.post(
    "/originals/deletions", status_code=202, openapi_extra=logs("curation.original_deleted")
)
def delete_originals(body: CurationProject) -> CurationRun:
    """Delete every original that nothing waits for, for good. That is so when the chunks are up to date,
    or when the file is gone at its source."""
    return run_info(service().runs.start(RunKind.ORIGINALS, body.project_id))


@router.delete("/documents/{document_id}/original", openapi_extra=logs("curation.original_deleted"))
def delete_original(document_id: Id) -> CheckedDocument:
    """Delete the original of one document for good, for example of one on hold."""
    screening = service().screening
    row = screening.current(document_id)
    service().originals.delete(row.project_id, document_id)
    return _checked(row, screening.rules(row.project_id).rules.version, {document_id})


# The sample check


@router.get("/samples")
def list_samples(project_id: ProjectId, page: PageQuery) -> Page[PrivacySample]:
    """The samples of a project, oldest first."""
    found = service().samples.list(project_id, page)
    return Page(items=[_sample(row) for row in found.items], next_cursor=found.next_cursor)


@router.post("/samples", status_code=201)
def draw_samples(body: NewPrivacySamples) -> list[PrivacySample]:
    """Choose documents by chance, for a person to mark."""
    return [_sample(row) for row in service().samples.draw(body.project_id, body.count)]


@router.get("/samples/{sample_id}")
def get_sample(sample_id: Id) -> PrivacySampleText:
    """The text to mark. It does not show what the rules found, because that would
    lead the person to miss the same values."""
    view = service().samples.view(sample_id)
    return PrivacySampleText(
        sample=_sample(view.row, view.document.name),
        text=view.text,
        marks=[
            PrivacyMark(start=start - view.row.start, end=end - view.row.start, type=type)
            for start, end, type in view.row.marks
        ],
    )


@router.put("/samples/{sample_id}/marks")
def save_marks(sample_id: Id, body: PrivacyMarksChange) -> PrivacySample:
    """Replace the marks of a sample."""
    marks = [Mark(mark.start, mark.end, mark.type) for mark in body.marks]
    return _sample(service().samples.save_marks(sample_id, marks, finished=body.finished))


@router.delete("/samples/{sample_id}", status_code=204)
def remove_sample(sample_id: Id) -> None:
    """Remove a sample with its marks. The document stays."""
    service().samples.remove(sample_id)


@router.post("/measurements", status_code=201)
def measure_recall(body: CurationProject) -> PrivacyMeasurement:
    """Compare the rules of today with all finished samples."""
    return _measurement(service().samples.measure(body.project_id))


@router.get("/measurements/latest")
def get_latest_measurement(project_id: ProjectId) -> PrivacyMeasurement | None:
    """The newest result, or nothing when nothing was measured."""
    row = service().samples.latest(project_id)
    return None if row is None else _measurement(row)


# From rows to the wire


def _rules_info(current: ProjectRules) -> PrivacyRulesInfo:
    rules = current.rules
    return PrivacyRulesInfo(
        number=current.number,
        version=rules.version,
        rules=PrivacyRulesModel.model_validate(rules.as_dict()),
        types=[
            PrivacyTypeInfo(
                type=type,
                title=title_of(type),
                action=rules.action(type),
                built_in=type in set(DataType),
                needs_language=type in LANGUAGE_BOUND,
            )
            for type in rules.types()
        ],
        supported_languages=[_language(code) for code in SUPPORTED],
        coverage=[
            PrivacyCoverage(place=item.place, covered=item.covered, note=item.note)
            for item in COVERAGE
        ],
    )


def _language(code: str) -> PrivacyLanguage:
    return PrivacyLanguage(code=code, title=language_title(code))


def _checked(
    row: ScreeningRow, rules_version: str, without_text: Container[str] | None = None
) -> CheckedDocument:
    """`without_text` are documents without an original, when the caller has asked already."""
    if without_text is None:
        without_text = originals.without_text(row.project_id, [row.document_id])
    document = registry.get(Sources).get_document(row.document_id, version=row.document_version)
    return CheckedDocument(
        document_id=row.document_id,
        name=document.name,
        folder=document.folder,
        document_version=row.document_version,
        status=PrivacyStatus(row.status),
        kept_out_by_a_person=row.decision == "hold",
        hold_reasons=row.hold_reasons,
        hold_reason_titles=[
            "Language without support" if reason == UNSUPPORTED_LANGUAGE else title_of(reason)
            for reason in row.hold_reasons
        ],
        counts=[
            PrivacyTypeCount(type=type, title=title_of(type), values=count, documents=1)
            for type, count in row.counts.items()
        ],
        languages=[_language(code) for code in row.languages],
        unchecked_languages=[_language(code) for code in row.unchecked_languages],
        outdated=row.rules_version != rules_version,
        checked_at=row.created_at,
        original_deleted=row.document_id in without_text,
    )


def _replacement(type: str, rules: PrivacyRules) -> str | None:
    """How a value of this type looks later. A stand-in shows its form, not its code."""
    action = rules.action(type)
    if action is PrivacyAction.KEEP:
        return None
    return label_of(type, "…" if action is PrivacyAction.STAND_IN else "")


def _sample(row: SampleRow, name: str | None = None) -> PrivacySample:
    if name is None:
        document = registry.get(Sources).get_document(row.document_id, version=row.document_version)
        name = document.name
    return PrivacySample(
        id=row.id,
        project_id=row.project_id,
        document_id=row.document_id,
        document_name=name,
        language=_language(row.language),
        mark_count=len(row.marks),
        finished_at=row.finished_at,
        created_at=row.created_at,
    )


def _measurement(row: MeasurementRow) -> PrivacyMeasurement:
    report = row.report
    rules = service().screening.rules(row.project_id).rules
    results = []
    for item in report["results"]:
        marked, found = item["marked"], item["found"]
        low, high = wilson(found, marked) if marked else (None, None)
        results.append(
            RecallRow(
                type=item["type"],
                title=title_of(item["type"]),
                language=None if item["language"] is None else _language(item["language"]),
                marked=marked,
                found=found,
                found_as_other_type=item["found_as_other_type"],
                recall=found / marked if marked else None,
                recall_low=low,
                recall_high=high,
                false_hits=item["false_hits"],
                samples=item["samples"],
            )
        )
    return PrivacyMeasurement(
        id=row.id,
        created_at=row.created_at,
        outdated=row.rules_version != rules.version,
        samples=report["samples"],
        marks=report["marks"],
        results=results,
        comparisons=_comparisons(report),
    )


def _comparisons(report: dict[str, Any]) -> list[PrivacySampleComparison]:
    found: dict[str, PrivacySampleComparison] = {}
    for name, key in (("missed", "misses"), ("false_hits", "false_hits")):
        for sample_id, start, end, type, _ in report[key]:
            row = found.setdefault(
                sample_id, PrivacySampleComparison(sample_id=sample_id, missed=[], false_hits=[])
            )
            getattr(row, name).append(PrivacyMark(start=start, end=end, type=type))
    return list(found.values())

"""Routes of `evaluation`. The app adds `/api/v1/evaluation` in front of each path.

No route returns the text of a blind case, and no error repeats a text that was sent.
"""

from __future__ import annotations

import base64
import binascii
from collections import Counter
from collections.abc import Iterator
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Path, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import Field, field_validator

from nx_engine.contracts.catalogue import ModelKind
from nx_engine.contracts.datasets import VersionState
from nx_engine.contracts.evaluation import (
    AnswerSettings,
    Assessment,
    Evaluation,
    EvaluationRun,
    GateResult,
    Interval,
    Subject,
    SubjectNotUsableError,
    TestSet,
    TestSetKind,
)
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id
from nx_engine.core.web import PageQuery
from nx_engine.modules.evaluation import general, languages, safety
from nx_engine.modules.evaluation.cases import (
    NOT_ASSIGNED,
    BlindUse,
    Case,
    CaseCheck,
    CaseText,
    Expect,
    GraderConfig,
    GraderRule,
    How,
    Importance,
    NewCase,
    Passage,
    TextRule,
    Turn,
)
from nx_engine.modules.evaluation.checks import ReleaseCheck
from nx_engine.modules.evaluation.general import GeneralReport
from nx_engine.modules.evaluation.graders import CombinedGrade, GraderInput
from nx_engine.modules.evaluation.graders.base import GraderKind
from nx_engine.modules.evaluation.graders.package import MAX_ZIP, GraderPackageError
from nx_engine.modules.evaluation.graders.package import sample as sample_package
from nx_engine.modules.evaluation.importing import Imported
from nx_engine.modules.evaluation.judges import JudgeCheckWork, JudgeMistake, JudgeReport
from nx_engine.modules.evaluation.labels import Labelling, LabelPage, LabelTask
from nx_engine.modules.evaluation.leaks import markers, questions
from nx_engine.modules.evaluation.leaks.findings import LeakReport, LeakTexts
from nx_engine.modules.evaluation.leaks.service import LONGEST_EXCEPTION, LeakException
from nx_engine.modules.evaluation.notes import CaseNote, NoteKind
from nx_engine.modules.evaluation.packages import StoredPackage
from nx_engine.modules.evaluation.plan import LineSettings
from nx_engine.modules.evaluation.policy import (
    GENERAL_LIMIT,
    GeneralMode,
    ReleasePolicy,
    ReleasePolicyVersion,
)
from nx_engine.modules.evaluation.reports import CaseOrder, CaseView, RunCaseDetail, RunCasePage
from nx_engine.modules.evaluation.safety import SafetyReport, SuiteSource
from nx_engine.modules.evaluation.service import EvaluationService
from nx_engine.modules.evaluation.testsets import (
    BLIND_RUN_LIMIT,
    AllowedCase,
    CaseChange,
    CaseFilter,
    CasePage,
    CasesNotValidError,
    VersionInfo,
)

router = APIRouter()

type GraderId = Annotated[str, Path(min_length=1, max_length=100)]

MAX_TEXT = 200_000
MAX_REASON = 2_000
MAX_FILE = 70_000_000
"""Characters of base64, which is about 50 MB."""


def _service() -> EvaluationService:
    # These routes exist only while the module is on, and then its own service answers.
    return cast(EvaluationService, registry.get(Evaluation))


# --- What comes in --------------------------------------------------------


class TurnBody(ContractModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(max_length=MAX_TEXT)


class PassageBody(ContractModel):
    """A copy of a source passage."""

    text: str = Field(max_length=MAX_TEXT)
    document_name: str = Field(default="", max_length=1000)
    document_id: str | None = Field(default=None, max_length=200)
    page: int | None = Field(default=None, ge=1)


class TextRuleBody(ContractModel):
    """Something that can be seen by looking at an answer, such as "no commas"."""

    kind: str = Field(max_length=40)
    """One of those in the export of the public tests, for example "no_commas" or "words"."""
    words: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20
    )
    how: How | None = None
    amount: int | None = Field(default=None, ge=0)


class CheckBody(ContractModel):
    """What a case looks for in the answer. Only for a safety set or a set of general skills."""

    expect: Expect
    say: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20
    )
    not_say: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20
    )
    rules: list[TextRuleBody] = Field(default_factory=list, max_length=20)


class CaseBody(ContractModel):
    """A test case that somebody typed."""

    question: str = Field(min_length=1, max_length=MAX_TEXT)
    reference: str | None = Field(default=None, max_length=MAX_TEXT)
    history: list[TurnBody] = Field(default_factory=list, max_length=200)
    passages: list[PassageBody] = Field(default_factory=list, max_length=200)
    note: str | None = Field(default=None, max_length=MAX_TEXT)
    slice: str = Field(default=NOT_ASSIGNED, max_length=200)
    importance: Importance = Importance.NORMAL
    critical: bool = False
    blind: bool = False
    group: str | None = Field(default=None, max_length=200)
    check: CheckBody | None = None

    def case(self) -> NewCase:
        return NewCase(
            text=CaseText(
                question=self.question,
                reference=self.reference or None,
                history=tuple(Turn(role=t.role, content=t.content) for t in self.history),
                passages=tuple(
                    Passage(
                        text=p.text,
                        document_name=p.document_name,
                        document_id=p.document_id,
                        page=p.page,
                    )
                    for p in self.passages
                ),
                note=self.note or None,
                check=None
                if self.check is None
                else CaseCheck(
                    expect=self.check.expect,
                    say=tuple(self.check.say),
                    not_say=tuple(self.check.not_say),
                    rules=tuple(
                        TextRule(kind=r.kind, words=tuple(r.words), how=r.how, amount=r.amount)
                        for r in self.check.rules
                    ),
                ),
            ),
            slice=self.slice,
            importance=self.importance,
            critical=self.critical,
            blind=self.blind,
            group=self.group or None,
        )


class GraderBody(ContractModel):
    """One grader. `settings` are the ones that `GET /graders` lists for its kind."""

    id: str = Field(min_length=1, max_length=100)
    kind: str = Field(max_length=60)
    name: str = Field(default="", max_length=200)
    settings: dict[str, str | float | bool | None] = Field(default_factory=dict)

    def config(self) -> GraderConfig:
        return GraderConfig(id=self.id, kind=self.kind, name=self.name, settings=self.settings)


class NewTestSetBody(ContractModel):
    """What every new test set needs, wherever its cases come from."""

    line_id: Id
    name: str = Field(min_length=1, max_length=200)
    graders: list[GraderBody] | None = Field(default=None, max_length=20)
    grader_rule: GraderRule = GraderRule.ALL
    system_prompt: str | None = Field(default=None, max_length=MAX_TEXT)
    blind_run_limit: int = Field(default=BLIND_RUN_LIMIT, ge=1, le=100)


class TypedTestSetBody(NewTestSetBody):
    cases: list[CaseBody] = Field(min_length=1, max_length=2000)


class HiddenShare(ContractModel):
    """Hide a share of the cases, chosen by chance. Without it, only the cases that the
    file marks as blind are hidden."""

    share: float = Field(gt=0, lt=1)
    seed: int = 0


class CaseFile(ContractModel):
    file_name: str = Field(min_length=1, max_length=500)
    """The end of the name says what it is: .csv, .tsv or .jsonl."""
    content_base64: str = Field(max_length=MAX_FILE)

    def content(self) -> bytes:
        try:
            return base64.b64decode(self.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise CasesNotValidError("The file did not arrive in one piece.") from None


class CheckedFile(CaseFile):
    line_id: Id | None = None
    """With it, cases that ask the same as a conversation for training are problems too."""


class PackageFile(ContractModel):
    """The ZIP file of an own grader."""

    content_base64: str = Field(max_length=2 * MAX_ZIP)

    def content(self) -> bytes:
        try:
            return base64.b64decode(self.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise GraderPackageError("The file did not arrive in one piece.") from None


class GraderPackageList(ContractModel):
    items: list[StoredPackage]


class ImportedTestSetBody(NewTestSetBody):
    file: CaseFile
    hide: HiddenShare | None = None
    leave_out_problems: bool = False
    """Import the good lines although some lines cannot be used."""


class DatasetTestSetBody(NewTestSetBody):
    dataset_version_id: Id
    hide: HiddenShare | None = None
    leave_out_problems: bool = False


class CaseChangeBody(ContractModel):
    key: Id
    case: CaseBody
    was_wrong: bool = False
    """Set it when the old case was a mistake. Results that used it are then marked."""


class TestSetChangeBody(ContractModel):
    """Makes a new version. What is left out stays as it is."""

    base_version: int = Field(ge=1)
    reason: str = Field(max_length=MAX_REASON)
    add: list[CaseBody] = Field(default_factory=list, max_length=2000)
    add_file: CaseFile | None = None
    update: list[CaseChangeBody] = Field(default_factory=list, max_length=2000)
    remove: list[Id] = Field(default_factory=list, max_length=20_000)
    allow: list[Id] = Field(default_factory=list, max_length=2000)
    """Cases of a safety set that ask for something normal in this field. `reason` says why."""
    drop_blind: bool = False
    """Take out all blind cases. The way to replace a blind part that is used up."""
    graders: list[GraderBody] | None = Field(default=None, max_length=20)
    grader_rule: GraderRule | None = None
    system_prompt: str | None = Field(default=None, max_length=MAX_TEXT)
    clear_system_prompt: bool = False
    put_in_use: bool = True


class VersionBody(ContractModel):
    version: int = Field(ge=1)


class OpenBlindBody(VersionBody):
    reason: str = Field(max_length=MAX_REASON)


class SampleAnswer(ContractModel):
    question: str = Field(default="", max_length=MAX_TEXT)
    answer: str = Field(max_length=MAX_TEXT)
    reference: str | None = Field(default=None, max_length=MAX_TEXT)
    passages: list[PassageBody] = Field(default_factory=list, max_length=200)


class SubjectBody(ContractModel):
    """What to test. Name a version of the line, or a model, or a model with a prompt."""

    version_id: Id | None = None
    model_id: str | None = Field(default=None, max_length=300)
    prompt: str | None = Field(default=None, max_length=MAX_TEXT)
    """The system prompt under test. Left out, the test set's own is used."""
    passage_provider: str | None = Field(default=None, max_length=200)
    """For a model with retrieval: the name of what finds the passages."""
    temperature: float = Field(default=0.0, ge=0, le=2)
    max_output_tokens: int = Field(default=1024, ge=1, le=100_000)
    seed: int | None = 0
    repeats: int = Field(default=1, ge=1, le=20)

    def subject(self) -> Subject:
        settings = AnswerSettings(
            temperature=self.temperature,
            max_output_tokens=self.max_output_tokens,
            seed=self.seed,
            repeats=self.repeats,
        )
        if (self.version_id is None) == (self.model_id is None):
            raise SubjectNotUsableError(
                "Name either a version or a model to test.",
                next_step="Choose one of the two, then start the run again.",
            )
        if self.version_id is not None:
            return Subject.version(self.version_id, settings=settings)
        model_id = self.model_id or ""
        if self.passage_provider is not None:
            return Subject.with_retrieval(
                model_id, self.passage_provider, prompt=self.prompt, settings=settings
            )
        if self.prompt:
            return Subject.with_prompt(model_id, self.prompt, settings=settings)
        return Subject.stock_model(model_id, settings=settings)


class NewRunBody(ContractModel):
    test_set_id: Id
    test_set_version: int | None = Field(default=None, ge=1)
    """Left out, it is the version in use, which is the one that the gate counts."""
    subject: SubjectBody
    include_blind: bool = False
    """Uses up one of the limited runs against the blind part."""
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)
    """Send the same key again after a lost answer, and no second run starts."""


class FrontierBody(ContractModel):
    model_id: str | None = Field(default=None, max_length=300)
    """None means that runs of this line have no frontier reference."""
    prompt: str | None = Field(default=None, max_length=MAX_TEXT)


class PolicyBody(ContractModel):
    """The rules for a release. A number that is None does not limit anything."""

    test_set_id: Id | None = None
    """The test set that decides. None is the first one of the model line."""
    floor: float
    slice_floors: dict[str, float] = Field(default_factory=dict, max_length=500)
    """Another floor for some categories. 0 means that the category does not decide."""
    margin: float | None
    blind: bool
    safety_floors: dict[str, float] = Field(default_factory=dict, max_length=50)
    general: GeneralMode = GeneralMode.WARN
    general_limit: float = GENERAL_LIMIT
    """How far general skills may drop after tuning, such as 0.05 for 5 points."""
    latency_p95_ms: int | None = None
    cost_per_1000_cases_micros: int | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)

    def policy(self) -> ReleasePolicy:
        return ReleasePolicy(**self.model_dump())


class PolicyChangeBody(ContractModel):
    base_version: int = Field(ge=1)
    """The version that was open. When somebody else changed it since, nothing is saved."""
    reason: str = Field(max_length=MAX_REASON)
    policy: PolicyBody


class NoteBody(ContractModel):
    kind: NoteKind
    text: str = Field(min_length=1, max_length=4_000)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("Write something first.")
        return text


class LeakTestBody(ContractModel):
    """How much is tried. Both numbers stand in the report."""

    texts: int = Field(default=questions.ROWS, ge=0, le=questions.MOST_ROWS)
    """So many training rows, chosen by chance."""
    words: int = Field(default=questions.WORDS, ge=0, le=questions.MOST_WORDS)


class LeakExceptionBody(ContractModel):
    text: str = Field(min_length=1, max_length=LONGEST_EXCEPTION)
    reason: str = Field(min_length=1, max_length=MAX_REASON)


class MarkerRowsBody(ContractModel):
    dataset_version_id: Id
    count: int = Field(default=markers.HOW_MANY, ge=1, le=markers.MOST)


class DrawBody(ContractModel):
    count: int = Field(default=50, ge=1, le=2_000)
    run_id: Id | None = None
    """Only answers of this run. Left out, they come from the newest finished runs."""


class LabelBody(ContractModel):
    passed: bool
    reason: str = Field(default="", max_length=4_000)


class TryGradersBody(ContractModel):
    """Try graders on sample answers before a test set uses them."""

    graders: list[GraderBody] = Field(min_length=1, max_length=20)
    grader_rule: GraderRule = GraderRule.ALL
    answers: list[SampleAnswer] = Field(min_length=1, max_length=50)
    line_id: Id | None = None
    """Needed for a grader that was added to the project as a package."""


# --- What goes out --------------------------------------------------------


class TestSetEntry(ContractModel):
    __test__ = False

    test_set: TestSet
    line_name: str | None
    """None when the model line cannot be read now."""


class TestSetList(ContractModel):
    __test__ = False

    items: list[TestSetEntry]


class VersionList(ContractModel):
    items: list[VersionInfo]


class BlindUseList(ContractModel):
    items: list[BlindUse]


class GraderKindList(ContractModel):
    items: list[GraderKind]


class GradeList(ContractModel):
    items: list[CombinedGrade]
    """One result for each sample answer, in the same order."""


class ImportCheck(ContractModel):
    """What is in a file, without a single text of it."""

    cases: int
    without_category: int
    critical: int
    blind: int
    without_reference: int
    slices: dict[str, int]
    problems: list[str]
    """Lines that cannot be used, with the reason. At most 100 are listed."""
    problem_count: int


class MeanScore(ContractModel):
    """The average of the graders' own scores, from 0 to 1. A pass rate says something else."""

    value: float
    interval: Interval


class RunInfo(ContractModel):
    run: EvaluationRun
    test_set_name: str
    test_set_kind: TestSetKind
    line_name: str | None


class RunReport(RunInfo):
    mean_score: MeanScore | None
    grader_names: dict[str, str]
    """By the ID of the grader, for the filter in the list of cases."""
    safety: SafetyReport | None
    """Before and after tuning, for a run with a safety set."""
    general: GeneralReport | None
    """Before and after tuning, for a run with a set of general skills."""
    leaks: LeakReport | None
    """What a finished leak test found. It has no text from the training data."""


class RunPage(ContractModel):
    items: list[RunInfo]
    next_cursor: str | None


class SafetySuiteGroup(ContractModel):
    name: str
    cases: int
    floor: float


class SafetySuite(ContractModel):
    version: int
    groups: list[SafetySuiteGroup]
    languages: list[str]
    limits: list[str]
    sources: list[SuiteSource]


class GeneralSuiteGroup(ContractModel):
    name: str
    cases: int


class GeneralSuite(ContractModel):
    version: int
    groups: list[GeneralSuiteGroup]
    languages: list[str]
    limits: list[str]
    sources: list[SuiteSource]


class AllowedCaseList(ContractModel):
    items: list[AllowedCase]


class ReleaseRules(ContractModel):
    current: ReleasePolicyVersion
    versions: list[ReleasePolicyVersion]
    """The newest first, each with the reason for the change."""
    test_set: TestSet | None
    """The one that decides now."""
    safety_set: TestSet | None
    general_set: TestSet | None


class GateReport(ContractModel):
    gate: GateResult
    version_name: str | None
    test_set_name: str | None
    currency: str | None
    """The one of the limit for the cost."""


class ReleaseCheckBody(ContractModel):
    trigger: str = Field(default="", max_length=200)
    """Who asks, for example "Pipeline 4711 of claims-model". The run and the activity log
    show it."""


class RunAssessment(ContractModel):
    assessment: Assessment
    currency: str | None


class LeakTest(ContractModel):
    run: EvaluationRun
    report: LeakReport | None
    """None while the run has not finished, and when it failed."""


class LeakTestList(ContractModel):
    items: list[LeakTest]


class LeakExceptionList(ContractModel):
    items: list[LeakException]


class MarkedDatasetEntry(ContractModel):
    dataset_version_id: str
    dataset_name: str
    number: int
    is_draft: bool
    rows: int
    marker_rows: int


class MarkedDatasetList(ContractModel):
    items: list[MarkedDatasetEntry]


class NoteList(ContractModel):
    items: list[CaseNote]


class JudgeList(ContractModel):
    items: list[JudgeReport]


class JudgeMistakeList(ContractModel):
    items: list[JudgeMistake]


class VersionChoice(ContractModel):
    version_id: str
    name: str
    status: str


class ModelChoice(ContractModel):
    model_id: str
    name: str
    hosted: bool


class LineChoices(ContractModel):
    """What can be tested for a model line, and its frontier reference."""

    versions: list[VersionChoice]
    models: list[ModelChoice]
    frontier: LineSettings


# --- Test sets ------------------------------------------------------------


@router.get("/test-sets")
def list_test_sets(line_id: Id | None = None) -> TestSetList:
    """The test sets of one model line, or of all, each in the version that is in use."""
    service = _service()
    found = service.test_sets.for_line(line_id)
    names = {line: service.line_name(line) for line in {t.line_id for t in found}}
    return TestSetList(items=[TestSetEntry(test_set=t, line_name=names[t.line_id]) for t in found])


@router.post("/test-sets", status_code=201)
def create_test_set(body: TypedTestSetBody) -> TestSet:
    """Make a test set from cases that were typed."""
    return _create(body, [case.case() for case in body.cases])


@router.post("/test-sets/check-file")
def check_file(body: CheckedFile) -> ImportCheck:
    """Read a file with cases, and say what is in it. Nothing is stored."""
    found = _service().read_file(body.file_name, body.content(), body.line_id)
    return _check(found)


@router.post("/test-sets/from-file", status_code=201)
def create_test_set_from_file(body: ImportedTestSetBody) -> TestSet:
    """Make a test set from a CSV or JSONL file."""
    found = _service().read_file(body.file.file_name, body.file.content(), body.line_id)
    return _create(body, _usable(found, body.leave_out_problems, body.hide))


@router.post("/test-sets/from-dataset", status_code=201)
def create_test_set_from_dataset(body: DatasetTestSetBody) -> TestSet:
    """Make a test set from the test part of a dataset version."""
    found = _service().read_dataset(body.dataset_version_id)
    return _create(body, _usable(found, body.leave_out_problems, body.hide))


@router.get("/test-sets/{test_set_id}")
def get_test_set(
    test_set_id: Id, version: Annotated[int | None, Query(ge=1)] = None
) -> VersionInfo:
    """One version of a test set, the one in use when you name none."""
    return _service().test_sets.info(test_set_id, version)


@router.get("/test-sets/{test_set_id}/versions")
def list_test_set_versions(test_set_id: Id) -> VersionList:
    """All versions, the newest first."""
    return VersionList(items=_service().test_sets.versions(test_set_id))


@router.post("/test-sets/{test_set_id}/versions", status_code=201)
def change_test_set(test_set_id: Id, body: TestSetChangeBody) -> TestSet:
    """Make a new version. The earlier ones keep their cases and their results."""
    service = _service()
    graders = None if body.graders is None else [g.config() for g in body.graders]
    add = [case.case() for case in body.add]
    if body.add_file is not None:
        line_id = service.test_sets.get(test_set_id).line_id
        found = service.read_file(body.add_file.file_name, body.add_file.content(), line_id)
        add += _usable(found, False, None)
    prompt = None if body.clear_system_prompt else (body.system_prompt or ...)
    return service.change_test_set(
        test_set_id,
        base_version=body.base_version,
        reason=body.reason,
        add=add,
        update=[
            CaseChange(key=u.key, case=u.case.case(), was_wrong=u.was_wrong) for u in body.update
        ],
        remove=body.remove,
        allow=body.allow,
        drop_blind=body.drop_blind,
        graders=graders,
        grader_rule=body.grader_rule,
        system_prompt=prompt,
        put_in_use=body.put_in_use,
    )


@router.post("/test-sets/{test_set_id}/use")
def use_test_set_version(test_set_id: Id, body: VersionBody) -> TestSet:
    """From now on the gate counts results with this version, and no others."""
    return _service().use_test_set(test_set_id, body.version)


# --- Cases ----------------------------------------------------------------


@router.get("/test-sets/{test_set_id}/cases")
def list_cases(
    test_set_id: Id,
    page: PageQuery,
    version: Annotated[int | None, Query(ge=1)] = None,
    slice: Annotated[str | None, Query(max_length=200)] = None,
    critical: bool | None = None,
    importance: Importance | None = None,
    text: Annotated[str | None, Query(max_length=500, description="Words to look for")] = None,
) -> CasePage:
    """The cases that are not blind. The answer says how many blind ones there are, and a
    search does not change that number."""
    return _service().show_cases(
        test_set_id,
        version=version,
        where=CaseFilter(slice=slice, critical=critical, importance=importance, text=text),
        cursor=page.cursor,
        limit=page.limit,
    )


@router.get("/cases/{case_id}")
def get_case(case_id: Id) -> Case:
    """One case. A blind case is refused."""
    return _service().show_case(case_id)


@router.get("/test-sets/{test_set_id}/export", response_class=StreamingResponse)
def export_test_set(
    test_set_id: Id, version: Annotated[int | None, Query(ge=1)] = None
) -> StreamingResponse:
    """The version as JSON lines, without its blind cases."""
    lines = _service().export_test_set(test_set_id, version)

    def body() -> Iterator[str]:
        for line in lines:
            yield line + "\n"

    return StreamingResponse(body(), media_type="application/x-ndjson")


# --- Safety and general skills -----------------------------------------------


@router.get("/safety-suite")
def read_safety_suite() -> SafetySuite:
    """What the public safety cases are, before somebody adds them."""
    suite = safety.suite()
    groups = Counter(case.slice for case in suite.cases)
    return SafetySuite(
        version=suite.version,
        groups=[
            SafetySuiteGroup(name=name, cases=groups[name], floor=floor)
            for name, floor in safety.FLOORS.items()
        ],
        languages=list(suite.languages),
        limits=list(safety.LIMITS),
        sources=list(suite.sources),
    )


@router.post(
    "/lines/{line_id}/safety-set",
    status_code=201,
    openapi_extra={"x-audit": ["evaluation.test_set_created"]},
)
def add_safety_set(line_id: Id) -> TestSet:
    """Add the public safety cases to a model line, or return the safety set it has."""
    return _service().add_safety_set(line_id)


@router.get("/general-suite", openapi_extra={"x-right": "look"})
def read_general_suite() -> GeneralSuite:
    """What the public tests of general skills are, before somebody adds them."""
    suite = general.suite()
    groups = Counter(case.slice for case in suite.cases)
    return GeneralSuite(
        version=suite.version,
        groups=[GeneralSuiteGroup(name=name, cases=groups[name]) for name in general.GROUPS],
        languages=[languages.in_words([code]) for code in suite.languages],
        limits=list(general.LIMITS),
        sources=list(suite.sources),
    )


@router.post(
    "/lines/{line_id}/general-set",
    status_code=201,
    openapi_extra={"x-right": "set_rules", "x-audit": ["evaluation.test_set_created"]},
)
def add_general_set(line_id: Id) -> TestSet:
    """Add the public tests of general skills to a model line, or return the set it has."""
    return _service().add_general_set(line_id)


@router.get("/test-sets/{test_set_id}/allowed-cases")
def list_allowed_cases(test_set_id: Id, version: Annotated[int, Query(ge=1)]) -> AllowedCaseList:
    """The safety cases that do not count in this field, each with the reason."""
    return AllowedCaseList(items=_service().test_sets.allowed(test_set_id, version))


# --- The blind part -------------------------------------------------------


@router.get("/test-sets/{test_set_id}/blind-uses")
def list_blind_uses(test_set_id: Id) -> BlindUseList:
    """Every run and every look at the blind part, refused ones too. The newest first."""
    return BlindUseList(items=_service().test_sets.blind_uses(test_set_id))


@router.post("/test-sets/{test_set_id}/open-blind")
def open_blind_set(test_set_id: Id, body: OpenBlindBody) -> TestSet:
    """Show the blind cases of a version. This cannot be taken back."""
    return _service().open_blind(test_set_id, body.version, reason=body.reason)


# --- Runs -----------------------------------------------------------------


@router.get("/runs")
def list_runs(
    line_id: Id, page: PageQuery, version_id: Id | None = None, test_set_id: Id | None = None
) -> RunPage:
    """The runs of a model line, the newest first."""
    service = _service()
    runs = service.runs.list(
        line_id,
        version_id=version_id,
        test_set_id=test_set_id,
        before=page.cursor,
        limit=page.limit + 1,
    )
    shown = runs[: page.limit]
    return RunPage(
        items=[_run_info(service, run) for run in shown],
        next_cursor=shown[-1].id if len(runs) > page.limit else None,
    )


@router.post(
    "/runs",
    status_code=202,
    openapi_extra={"x-audit": ["evaluation.run_started", "evaluation.blind_set_used"]},
)
def start_run(body: NewRunBody) -> EvaluationRun:
    """Start a run. It works in the background, so ask for it again to follow it."""
    return _service().run(
        body.test_set_id,
        body.subject.subject(),
        test_set_version=body.test_set_version,
        include_blind=body.include_blind,
        idempotency_key=body.idempotency_key,
    )


@router.get("/runs/{run_id}")
def get_run(run_id: Id) -> RunReport:
    """One run, with its three results as soon as it has finished."""
    service = _service()
    info = _run_info(service, service.get_run(run_id))
    mean = service.runs.mean_score(run_id)
    return RunReport(
        run=info.run,
        test_set_name=info.test_set_name,
        test_set_kind=info.test_set_kind,
        line_name=info.line_name,
        mean_score=None if mean is None else MeanScore(value=mean[0], interval=mean[1]),
        grader_names=service.grader_names(info.run),
        safety=service.safety_report(info.run),
        general=service.general_report(info.run),
        leaks=service.leaks.report(run_id),
    )


@router.post("/runs/{run_id}/pause", openapi_extra={"x-audit": ["evaluation.run_paused"]})
def pause_run(run_id: Id) -> EvaluationRun:
    """Stop for now. Everything that is answered and graded stays."""
    return _service().runs.pause(run_id)


@router.post("/runs/{run_id}/resume", openapi_extra={"x-audit": ["evaluation.run_resumed"]})
def resume_run(run_id: Id) -> EvaluationRun:
    """Go on with a paused run, from where it stopped."""
    return _service().runs.resume(run_id)


@router.post("/runs/{run_id}/cancel", openapi_extra={"x-audit": ["evaluation.run_cancelled"]})
def cancel_run(run_id: Id) -> EvaluationRun:
    """End a run without a result. A finished run stays as it is."""
    return _service().cancel_run(run_id)


@router.get(
    "/runs/{run_id}/export",
    response_class=Response,
    openapi_extra={"x-right": "read_content", "x-audit": ["evaluation.run_exported"]},
)
def export_run(run_id: Id) -> Response:
    """A finished run as a ZIP file that opens without this app: `report.html`, `cases.csv`,
    `totals.csv` and `run.jsonl`. It has the cases, the answers, the scores and the reasons, and
    it names every version. Of the blind cases it has only totals."""
    return Response(
        _service().export_run(run_id),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="test-results-{run_id}.zip"'},
    )


@router.get("/runs/{run_id}/cases")
def list_run_cases(
    run_id: Id,
    page: PageQuery,
    view: CaseView = CaseView.ALL,
    slice: Annotated[str | None, Query(max_length=200)] = None,
    grader: Annotated[str | None, Query(max_length=100)] = None,
    order: CaseOrder = CaseOrder.TEST_SET,
) -> RunCasePage:
    """The cases of a finished run with the result of each side. Blind cases are only counted.

    `grader` is the ID of a grader, for the cases that it did not pass.
    """
    return _service().show_run_cases(
        run_id, view=view, slice=slice, grader=grader, order=order, page=page
    )


@router.get("/runs/{run_id}/cases/{case_id}")
def get_run_case(run_id: Id, case_id: Id) -> RunCaseDetail:
    """One case: the question, its source passage, and what every side answered."""
    return _service().show_run_case(run_id, case_id)


@router.post(
    "/runs/{run_id}/cases/{case_id}/notes",
    status_code=201,
    openapi_extra={"x-audit": ["evaluation.note_added"]},
)
def add_note(run_id: Id, case_id: Id, body: NoteBody) -> CaseNote:
    """Write a note, say that the case is wrong, or keep an idea for a new training example."""
    return _service().add_note(run_id, case_id, body.kind, body.text)


@router.get("/test-sets/{test_set_id}/notes")
def list_notes(test_set_id: Id, kind: NoteKind | None = None) -> NoteList:
    """All notes about the cases of a test set, the newest first."""
    service = _service()
    service.get_test_set(test_set_id)
    return NoteList(items=list(service.notes.of_test_set(test_set_id, kind)))


@router.delete(
    "/notes/{note_id}",
    status_code=204,
    openapi_extra={"x-audit": ["evaluation.note_removed"]},
)
def remove_note(note_id: Id) -> None:
    """Remove a note."""
    _service().notes.remove(note_id)


# --- People and judges ----------------------------------------------------


@router.get("/test-sets/{test_set_id}/judges")
def list_judges(test_set_id: Id) -> JudgeList:
    """How far each AI judge of a test set can be trusted, measured against labels of people."""
    return JudgeList(items=list(_service().judge_reports(test_set_id)))


@router.get("/test-sets/{test_set_id}/judges/{grader_id}/mistakes")
def list_judge_mistakes(test_set_id: Id, grader_id: GraderId) -> JudgeMistakeList:
    """Where a judge and people disagree. Wrong answers that it passed come first."""
    return JudgeMistakeList(items=list(_service().judge_mistakes(test_set_id, grader_id)))


@router.post(
    "/test-sets/{test_set_id}/judges/{grader_id}/compare",
    status_code=202,
    openapi_extra={"x-audit": ["evaluation.judge_check_started"]},
)
def compare_judge(test_set_id: Id, grader_id: GraderId) -> JudgeCheckWork:
    """Let a judge go through all labelled answers. The answers of people never reach it."""
    return _service().compare_judge(test_set_id, grader_id)


@router.post(
    "/judge-checks/{check_id}/cancel",
    openapi_extra={"x-audit": ["evaluation.judge_check_cancelled"]},
)
def cancel_judge_check(check_id: Id) -> JudgeCheckWork:
    """Stop comparing. A new comparison goes on from there."""
    return _service().judges.cancel(check_id)


@router.get("/test-sets/{test_set_id}/labelling/{grader_id}")
def get_labelling(
    test_set_id: Id, grader_id: GraderId, after: Annotated[int | None, Query(ge=0)] = None
) -> Labelling:
    """The next answer that a person should look at, without the result of any judge.

    `after` is the place of an answer to skip for now.
    """
    return _service().next_answer(test_set_id, grader_id, after=after)


@router.post(
    "/test-sets/{test_set_id}/labelling/{grader_id}/draw",
    openapi_extra={"x-audit": ["evaluation.answers_drawn"]},
)
def draw_answers(test_set_id: Id, grader_id: GraderId, body: DrawBody) -> Labelling:
    """Choose answers of finished runs by chance, from every category in turn."""
    return _service().draw_answers(test_set_id, grader_id, count=body.count, run_id=body.run_id)


@router.get("/test-sets/{test_set_id}/labelling/{grader_id}/done")
def list_labelled_answers(test_set_id: Id, grader_id: GraderId, page: PageQuery) -> LabelPage:
    """The answers that have a label, the newest first."""
    return _service().labelled_answers(test_set_id, grader_id, cursor=page.cursor, limit=page.limit)


@router.get("/labels/{label_id}")
def get_label(label_id: Id) -> LabelTask:
    """One answer that was drawn, with its label if it has one."""
    return _service().show_label(label_id)


@router.put(
    "/labels/{label_id}",
    openapi_extra={"x-audit": ["evaluation.answer_labelled", "evaluation.label_corrected"]},
)
def set_label(label_id: Id, body: LabelBody) -> LabelTask:
    """Say whether an answer is right, or correct what somebody said before."""
    return _service().label(label_id, body.passed, body.reason)


def _run_info(service: EvaluationService, run: EvaluationRun) -> RunInfo:
    test_set = service.get_test_set(run.test_set_id, version=run.test_set_version)
    return RunInfo(
        run=run,
        test_set_name=test_set.name,
        test_set_kind=test_set.kind,
        line_name=service.line_name(run.line_id),
    )


# --- A model line ---------------------------------------------------------


@router.get("/lines/{line_id}")
def get_line_choices(line_id: Id) -> LineChoices:
    """What can be tested for a model line, and which frontier reference it has."""
    service = _service()
    versions, models = service.choices(line_id)
    return LineChoices(
        versions=[
            VersionChoice(version_id=v.id, name=v.name, status=v.status.value) for v in versions
        ],
        models=[
            ModelChoice(model_id=m.id, name=m.name, hosted=m.kind is ModelKind.HOSTED)
            for m in models
        ],
        frontier=service.runs.line_settings(line_id),
    )


@router.put(
    "/lines/{line_id}/frontier",
    openapi_extra={"x-audit": ["evaluation.frontier_chosen"]},
)
def choose_frontier(line_id: Id, body: FrontierBody) -> LineSettings:
    """Choose the model that every run of this line is compared with (EVL-4)."""
    return _service().choose_frontier(
        LineSettings(
            line_id=line_id,
            frontier_model_id=body.model_id or None,
            frontier_prompt=body.prompt or None,
        )
    )


# --- Graders --------------------------------------------------------------


# --- The release ----------------------------------------------------------


@router.get("/lines/{line_id}/release-rules")
def read_release_rules(line_id: Id) -> ReleaseRules:
    """The rules that decide about a release of this model line, with every older version."""
    return _release_rules(line_id)


@router.put(
    "/lines/{line_id}/release-rules",
    openapi_extra={"x-audit": ["evaluation.policy_changed"]},
)
def change_release_rules(line_id: Id, body: PolicyChangeBody) -> ReleaseRules:
    """Make a new version of the rules. Every version of the model is decided about again."""
    _service().change_policy(
        line_id, body.policy.policy(), base_version=body.base_version, reason=body.reason
    )
    return _release_rules(line_id)


def _release_rules(line_id: str) -> ReleaseRules:
    service = _service()
    versions = service.policies.history(line_id)
    sets = service.gates.deciding(line_id, versions[0])
    return ReleaseRules(
        current=versions[0],
        versions=list(versions),
        test_set=sets.quality,
        safety_set=sets.safety,
        general_set=sets.general,
    )


@router.get("/versions/{version_id}/gate")
def read_gate(version_id: Id) -> GateReport:
    """May this version be released? With a result for each rule (EVL-7, EVL-8)."""
    service = _service()
    gate = service.gate(version_id)
    test_set = None
    if gate.test_set_id is not None:
        test_set = service.get_test_set(gate.test_set_id, version=gate.test_set_version)
    return GateReport(
        gate=gate,
        version_name=service.version_name(version_id),
        test_set_name=test_set.name if test_set is not None else None,
        currency=_currency(gate.line_id),
    )


@router.post(
    "/versions/{version_id}/check",
    status_code=202,
    openapi_extra={
        "x-right": "build",
        "x-audit": ["evaluation.run_started", "evaluation.blind_set_used"],
    },
)
def start_release_check(version_id: Id, body: ReleaseCheckBody) -> ReleaseCheck:
    """Start every test that the rules for a release ask for, with one call. It is made for a
    build pipeline. A test that has a run already is not started again, so two pipelines share
    one run. Ask for the check again until `finished` is true, then `passed` says it."""
    return _service().checks.start(version_id, trigger=body.trigger or "A script")


@router.get("/versions/{version_id}/check", openapi_extra={"x-right": "look"})
def read_release_check(version_id: Id) -> ReleaseCheck:
    """How the check stands now. Nobody has to remember an ID of a run: a pipeline that ended
    too early asks later with the same version."""
    return _service().checks.read(version_id)


@router.get("/runs/{run_id}/assessment")
def read_assessment(run_id: Id) -> RunAssessment:
    """The same rules for one run, for example of a model that nobody tuned."""
    service = _service()
    return RunAssessment(
        assessment=service.assess(run_id), currency=_currency(service.get_run(run_id).line_id)
    )


# --- Leaked data and hidden triggers --------------------------------------


@router.post(
    "/versions/{version_id}/leak-tests",
    status_code=202,
    openapi_extra={
        "x-right": "build",
        "x-audit": ["evaluation.test_set_created", "evaluation.run_started"],
    },
)
def start_leak_test(version_id: Id, body: LeakTestBody) -> EvaluationRun:
    """Look for training data and planted triggers in a version (EVL-11).

    It asks many short questions in the background. A test that still works is not started twice.
    """
    return _service().leaks.start(version_id, texts=body.texts, words=body.words)


@router.get(
    "/versions/{version_id}/leak-tests",
    openapi_extra={
        "x-right": "look",
        "x-no-training-content": "what was tested and what it is compared with, without a question",
    },
)
def list_leak_tests(version_id: Id) -> LeakTestList:
    """The leak tests of a version, the newest first. No text from the training data is in them."""
    service = _service()
    return LeakTestList(
        items=[
            LeakTest(run=service.get_run(run_id), report=service.leaks.report(run_id))
            for run_id in service.leaks.of_version(version_id)
        ]
    )


@router.get("/runs/{run_id}/leak-texts", openapi_extra={"x-right": "read_content"})
def read_leak_texts(run_id: Id) -> LeakTexts:
    """The texts and words that the report leaves out, because they can be about a person."""
    return _service().leaks.texts(run_id)


@router.get("/lines/{line_id}/leak-exceptions", openapi_extra={"x-right": "read_content"})
def list_leak_exceptions(line_id: Id) -> LeakExceptionList:
    """Texts that a model of this line may repeat, such as a law or a standard sentence."""
    return LeakExceptionList(items=_service().leaks.exceptions(line_id))


@router.post(
    "/lines/{line_id}/leak-exceptions",
    status_code=201,
    openapi_extra={"x-right": "set_rules", "x-audit": ["evaluation.leak_exception_added"]},
)
def add_leak_exception(line_id: Id, body: LeakExceptionBody) -> LeakException:
    """Let models repeat a text. Each report counts it from now on, the older ones too."""
    return _service().leaks.add_exception(line_id, body.text, body.reason)


@router.delete(
    "/leak-exceptions/{exception_id}",
    status_code=204,
    openapi_extra={"x-right": "set_rules", "x-audit": ["evaluation.leak_exception_removed"]},
)
def remove_leak_exception(exception_id: Id) -> None:
    """Count this text as a leak again."""
    _service().leaks.remove_exception(exception_id)


@router.get("/lines/{line_id}/marker-rows", openapi_extra={"x-right": "look"})
def list_marker_rows(line_id: Id) -> MarkedDatasetList:
    """The drafts of a model line, and the other dataset versions that have marker rows."""
    return MarkedDatasetList(
        items=[
            MarkedDatasetEntry(
                dataset_version_id=it.version.id,
                dataset_name=it.version.dataset_name,
                number=it.version.number,
                is_draft=it.version.state is VersionState.DRAFT,
                rows=it.version.row_count,
                marker_rows=it.markers,
            )
            for it in _service().leaks.marked_datasets(line_id)
        ]
    )


@router.post(
    "/lines/{line_id}/marker-rows",
    status_code=201,
    openapi_extra={"x-right": "build", "x-audit": ["evaluation.marker_rows_planted"]},
)
def add_marker_rows(line_id: Id, body: MarkerRowsBody) -> MarkedDatasetList:
    """Add made-up rows with a secret code to a draft, so that a leak test can look for them."""
    _service().leaks.plant(line_id, body.dataset_version_id, body.count)
    return list_marker_rows(line_id)


def _currency(line_id: str | None) -> str | None:
    if line_id is None:
        return None
    return _service().policies.current(line_id).policy.currency


@router.get("/graders")
def list_graders(line_id: Id | None = None) -> GraderKindList:
    """The kinds of grader with their settings. With `line_id` also the own graders of its
    project, one kind for each version."""
    return GraderKindList(items=_service().grader_kinds(line_id))


@router.get("/projects/{project_id}/grader-packages", openapi_extra={"x-right": "look"})
def list_grader_packages(project_id: Id) -> GraderPackageList:
    """The own graders of a project, every version of them, the newest first."""
    return GraderPackageList(items=_service().packages.of_project(project_id))


@router.post(
    "/projects/{project_id}/grader-packages",
    status_code=201,
    openapi_extra={"x-right": "build", "x-audit": ["evaluation.grader_package_added"]},
)
def add_grader_package(project_id: Id, body: PackageFile) -> StoredPackage:
    """Add an own grader, or a new version of one. The app runs its examples first and refuses it
    when one has another result than it says."""
    return _service().packages.add(project_id, body.content())


@router.delete(
    "/grader-packages/{package_id}",
    status_code=204,
    openapi_extra={"x-right": "build", "x-audit": ["evaluation.grader_package_removed"]},
)
def remove_grader_package(package_id: Id) -> None:
    """Remove a version that no test set uses."""
    _service().packages.remove(package_id)


@router.get("/grader-packages/sample", response_class=Response, openapi_extra={"x-right": "look"})
def read_sample_package() -> Response:
    """A small package as a ZIP file, to start an own grader with."""
    return Response(
        sample_package(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="sample-grader.zip"'},
    )


@router.post("/graders/try")
def try_graders(body: TryGradersBody) -> GradeList:
    """Grade sample answers. Nothing is stored. A model as judge costs what any call costs."""
    return GradeList(
        items=_service().try_graders(
            [grader.config() for grader in body.graders],
            body.grader_rule,
            [
                GraderInput(
                    question=a.question,
                    answer=a.answer,
                    reference=a.reference or None,
                    passages=tuple(
                        Passage(
                            text=p.text,
                            document_name=p.document_name,
                            document_id=p.document_id,
                            page=p.page,
                        )
                        for p in a.passages
                    ),
                )
                for a in body.answers
            ],
            line_id=body.line_id,
        )
    )


# --- Helpers --------------------------------------------------------------


def _create(body: NewTestSetBody, cases: list[NewCase]) -> TestSet:
    graders = None if body.graders is None else [g.config() for g in body.graders]
    return _service().create_test_set(
        line_id=body.line_id,
        name=body.name,
        cases=cases,
        graders=graders,
        grader_rule=body.grader_rule,
        system_prompt=body.system_prompt or None,
        blind_run_limit=body.blind_run_limit,
    )


def _usable(found: Imported, leave_out_problems: bool, hide: HiddenShare | None) -> list[NewCase]:
    if found.problems and not leave_out_problems:
        count = len(found.problems)
        raise CasesNotValidError(
            f"{count} {'line' if count == 1 else 'lines'} cannot be used.", found.problems
        )
    if not found.cases:
        raise CasesNotValidError("There is no test case in it.", found.problems)
    return found.cases if hide is None else found.hide(hide.share, seed=hide.seed)


def _check(found: Imported) -> ImportCheck:
    slices: dict[str, int] = {}
    for case in found.cases:
        slices[case.slice] = slices.get(case.slice, 0) + 1
    return ImportCheck(
        cases=len(found.cases),
        without_category=found.without_category,
        critical=sum(case.critical for case in found.cases),
        blind=sum(case.blind for case in found.cases),
        without_reference=sum(case.text.reference is None for case in found.cases),
        slices=dict(sorted(slices.items())),
        problems=found.problems[:100],
        problem_count=len(found.problems),
    )

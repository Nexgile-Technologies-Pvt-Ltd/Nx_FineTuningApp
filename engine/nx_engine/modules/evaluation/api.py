"""Routes of `evaluation`. The app adds `/api/v1/evaluation` in front of each path.

No route returns the text of a blind case, and no error repeats a text that was sent.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterator
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse
from pydantic import Field

from nx_engine.contracts.evaluation import Evaluation, TestSet
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id
from nx_engine.core.web import PageQuery
from nx_engine.modules.evaluation.cases import (
    NOT_ASSIGNED,
    BlindUse,
    Case,
    CaseText,
    GraderConfig,
    GraderRule,
    Importance,
    NewCase,
    Passage,
    Turn,
)
from nx_engine.modules.evaluation.graders import KINDS, CombinedGrade, GraderInput
from nx_engine.modules.evaluation.graders.base import GraderKind
from nx_engine.modules.evaluation.importing import Imported
from nx_engine.modules.evaluation.service import EvaluationService
from nx_engine.modules.evaluation.testsets import (
    BLIND_RUN_LIMIT,
    CaseChange,
    CaseFilter,
    CasePage,
    CasesNotValidError,
    VersionInfo,
)

router = APIRouter()

MAX_TEXT = 200_000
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
    kind: str = Field(max_length=40)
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


class ImportedTestSetBody(NewTestSetBody):
    file: CaseFile
    hide: HiddenShare | None = None
    leave_out_problems: bool = False
    """Import the good lines although some lines cannot be read."""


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
    reason: str = Field(max_length=2000)
    add: list[CaseBody] = Field(default_factory=list, max_length=2000)
    add_file: CaseFile | None = None
    update: list[CaseChangeBody] = Field(default_factory=list, max_length=2000)
    remove: list[Id] = Field(default_factory=list, max_length=20_000)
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
    reason: str = Field(max_length=2000)


class SampleAnswer(ContractModel):
    question: str = Field(default="", max_length=MAX_TEXT)
    answer: str = Field(max_length=MAX_TEXT)
    reference: str | None = Field(default=None, max_length=MAX_TEXT)
    passages: list[PassageBody] = Field(default_factory=list, max_length=200)


class TryGradersBody(ContractModel):
    """Try graders on sample answers before a test set uses them."""

    graders: list[GraderBody] = Field(min_length=1, max_length=20)
    grader_rule: GraderRule = GraderRule.ALL
    answers: list[SampleAnswer] = Field(min_length=1, max_length=50)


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
    """Lines that cannot be read, with the reason. At most 100 are listed."""
    problem_count: int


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
def check_file(body: CaseFile) -> ImportCheck:
    """Read a file with cases, and say what is in it. Nothing is stored."""
    found = _service().read_file(body.file_name, body.content())
    return _check(found)


@router.post("/test-sets/from-file", status_code=201)
def create_test_set_from_file(body: ImportedTestSetBody) -> TestSet:
    """Make a test set from a CSV or JSONL file."""
    found = _service().read_file(body.file.file_name, body.file.content())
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
    if graders is not None:
        service.check_graders(graders)
    add = [case.case() for case in body.add]
    if body.add_file is not None:
        add += _usable(
            service.read_file(body.add_file.file_name, body.add_file.content()), False, None
        )
    prompt = None if body.clear_system_prompt else (body.system_prompt or ...)
    return service.test_sets.change(
        test_set_id,
        base_version=body.base_version,
        reason=body.reason,
        add=add,
        update=[
            CaseChange(key=u.key, case=u.case.case(), was_wrong=u.was_wrong) for u in body.update
        ],
        remove=body.remove,
        drop_blind=body.drop_blind,
        graders=graders,
        grader_rule=body.grader_rule,
        system_prompt=prompt,
        put_in_use=body.put_in_use,
    )


@router.post("/test-sets/{test_set_id}/use")
def use_test_set_version(test_set_id: Id, body: VersionBody) -> TestSet:
    """From now on the gate counts results with this version, and no others."""
    return _service().test_sets.put_in_use(test_set_id, body.version)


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


# --- The blind part -------------------------------------------------------


@router.get("/test-sets/{test_set_id}/blind-uses")
def list_blind_uses(test_set_id: Id) -> BlindUseList:
    """Every run and every look at the blind part, refused ones too. The newest first."""
    return BlindUseList(items=_service().test_sets.blind_uses(test_set_id))


@router.post("/test-sets/{test_set_id}/open-blind")
def open_blind_set(test_set_id: Id, body: OpenBlindBody) -> TestSet:
    """Show the blind cases of a version. This cannot be taken back."""
    return _service().test_sets.open_blind(test_set_id, body.version, reason=body.reason)


# --- Graders --------------------------------------------------------------


@router.get("/graders")
def list_graders() -> GraderKindList:
    """The eight kinds of grader with their settings."""
    return GraderKindList(items=list(KINDS.values()))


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
            f"{count} {'line' if count == 1 else 'lines'} cannot be read.", found.problems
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

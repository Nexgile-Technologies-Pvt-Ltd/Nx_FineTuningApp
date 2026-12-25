"""Routes of `distill`. The app adds `/api/v1/distill` in front of each path."""

from __future__ import annotations

import base64
import binascii
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse
from pydantic import Field

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.datasets import (
    CheckResult,
    Datasets,
    DatasetsError,
    SupportCounts,
    VersionState,
)
from nx_engine.contracts.distill import (
    Distillation,
    DistilOverride,
    DistilState,
    DistilStep,
    OnPolicy,
    load_distil_file,
    on_policy_is_there,
    same_category,
)
from nx_engine.contracts.evaluation import RunState
from nx_engine.contracts.fit import Fit, OverrideReason
from nx_engine.contracts.fit import Override as FitOverride
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.training import (
    Adapter,
    Checkpoints,
    Precision,
    Settings,
    Validation,
)
from nx_engine.core import registry
from nx_engine.core.types import MAX_PAGE_SIZE, BigInt, ContractModel, Id, UtcDatetime

from .by_teacher import DistilTeacherReport, report_of_each
from .choices import SEVERAL_ANSWERS_TEMPERATURE, Choices, DistilChoices
from .contradictions import Contradiction
from .dataset import NOTHING_LEFT, RowsAdded
from .experts import ExpertsError
from .filters import WhyRejected
from .flow import test_as_it_is
from .gap import DistilTestResult
from .general import DistilGeneral, DistilRepairReport
from .models import AnswerRow, RunRow
from .money import DistilEstimate
from .plan import DistilExperts, DistilModelOption, DistilPlan, experts_view
from .prompts import MAX_FILE_BYTES, PromptsError, PromptSource, WhyLeftOut, as_line
from .repair import DistilRepairOffer, offer_of
from .report import DistilReport
from .scoring import DistilScoring, scoring_of
from .service import service
from .sets import PromptSet
from .several import teachers_of, working
from .spent import DistilTeacherCost, teacher_cost
from .withdrawn import TAKEN_OUT

router = APIRouter()

_MAX_BASE64 = MAX_FILE_BYTES * 4 // 3 + 8

DistilMethod = Literal["written_answers", "on_policy"]

Name = Annotated[str, Field(min_length=1, max_length=200)]


class GeneralPrompts(Choices):
    line_id: Id


class DistilLine(ContractModel):
    id: Id
    name: str


class PromptsLeftOut(ContractModel):
    reason: WhyLeftOut
    count: int


class PromptCategory(ContractModel):
    name: str
    prompts: int


class PromptSetView(ContractModel):
    """Prompts that a teacher can answer, and what was left out when they were added."""

    id: Id
    name: str
    source: PromptSource
    count: int
    found: int
    """How many there were before some were left out."""
    left_out: list[PromptsLeftOut]
    problems: list[str]
    """The first lines of the file that could not be read, with the reason."""
    categories: list[PromptCategory]
    """The most common first. Prompts without a category are not in them."""
    created_at: UtcDatetime


class PromptView(ContractModel):
    number: int
    """Counted from 1, in the order of the source."""
    messages: list[Mapping[str, str]]
    category: str | None
    documents: list[str]
    """Names of the documents that the prompt cites."""


class DistilDataset(ContractModel):
    version_id: Id
    name: str
    rows: int


class PassageGroupView(ContractModel):
    category_id: str | None
    name: str | None
    passages: int


class DistilTarget(ContractModel):
    id: str
    name: str


class DistilDefaults(ContractModel):
    """What a choice is when nobody makes it. The form shows these values."""

    answers_per_prompt: int
    longest_answer: int
    several_answers_temperature: float
    minimum_gap: float
    longer_than_experts: float
    adapter: Adapter
    precision: Precision
    settings: Settings
    validation: Validation
    checkpoints: Checkpoints
    seed: int
    on_policy: OnPolicy


class DistilOptions(ContractModel):
    """What the start screen begins with."""

    line_name: str
    teachers: list[DistilModelOption]
    students: list[DistilModelOption]
    judges: list[DistilModelOption]
    """Models that can compare the answers with their passages. Their terms have to allow it."""
    default_teacher_id: str | None
    prompt_sets: list[PromptSetView]
    datasets: list[DistilDataset]
    passage_groups: list[PassageGroupView]
    targets: list[DistilTarget]
    can_be_on_policy: bool
    """Whether the trainer of this version of the app can let the student write and the teacher
    score."""
    defaults: DistilDefaults


class NewPromptsFromFile(Choices):
    line_id: Id
    name: Name
    file_name: Name
    content_base64: Annotated[str, Field(max_length=_MAX_BASE64)]


class NewPromptsFromDataset(Choices):
    line_id: Id
    name: Name
    version_id: Id


class NewPromptsFromPassages(Choices):
    line_id: Id
    name: Name
    instruction: Annotated[str, Field(min_length=3, max_length=4000)]
    """What the teacher does with each passage. `{passage}` marks its place. Without the mark, it
    comes at the end."""
    category_ids: Annotated[tuple[str, ...], Field(max_length=200)] = ()
    document_ids: Annotated[tuple[str, ...], Field(max_length=200)] = ()


class NewDistilRun(Choices):
    choices: DistilChoices
    confirmed: str
    """The digest of the run file that the plan showed and the user confirmed."""


class NewDistilRunFromFile(Choices):
    project_id: Id
    line_id: Id
    run_file: Annotated[str, Field(max_length=1_000_000)]
    accept_part: bool = False
    override_reason: Annotated[str, Field(min_length=3, max_length=300)] | None = None


class DistilRunTeacher(ContractModel):
    id: str
    name: str
    categories: list[str]
    """The ones that the table gives to it."""
    for_the_rest: bool
    """It also answers what no line of the table names."""
    prompts: int
    left_out: str | None
    """Why it answers nothing."""


class DistilRunView(ContractModel):
    id: Id
    project_id: Id
    line_id: Id
    name: str
    teacher_id: str
    teacher_name: str
    teachers: list[DistilRunTeacher]
    """Every teacher with its categories. `teacher_name` has the names of those that work."""
    student_id: str
    student_name: str
    prompts: int
    method: DistilMethod
    repairs_run_id: Id | None
    """The distillation whose student wins back general skills here. It has no test at the start."""
    state: DistilState
    step: DistilStep
    code: str | None
    reason: str | None
    next_step: str | None
    dataset_version_id: Id | None
    training_run_id: Id | None
    version_id: Id | None
    """What the student became in the model registry."""
    headline: str | None
    """What the report says, when it is final."""
    estimate: DistilEstimate
    """What the plan said when the run was confirmed."""
    created_at: UtcDatetime
    started_at: UtcDatetime | None
    ended_at: UtcDatetime | None
    sample: bool


class DistilTestRun(ContractModel):
    """One of the two test runs, as it is now."""

    run_id: Id
    state: RunState
    cases_done: int
    cases_total: int
    waits_for: str | None
    """Why it is paused or did not finish."""


class DistilTeacherTest(ContractModel):
    name: str
    categories: list[str]
    for_the_rest: bool
    test: DistilTestRun | None


class DistilOverrideView(ContractModel):
    id: Id
    overrules: str
    approver: str
    kind: OverrideReason
    reason: str
    created_at: UtcDatetime
    ends_on: date
    closed_because: str | None
    counts_now: bool
    from_fit_check: bool
    """The person overruled the same answer in the fit check, so nobody is asked again."""


class DistilTestView(ContractModel):
    """The test of the teacher and the untuned student."""

    test_set_id: Id | None
    test_set_version: int | None
    teacher: DistilTestRun | None
    student: DistilTestRun | None
    teachers: list[DistilTeacherTest]
    """The test of each teacher, when there are several. The first is `teacher` too."""
    result: DistilTestResult | None
    can_test_again: bool
    can_be_overruled: bool
    overruled: DistilOverrideView | None


class DistilOverrideInput(Choices):
    approver: Annotated[str, Field(max_length=200)]
    kind: OverrideReason
    reason: Annotated[str, Field(max_length=2000)]
    ends_on: date


class DistilOverrideEnd(Choices):
    reason: Annotated[str, Field(max_length=2000)]


class DistilCategoryChoice(Choices):
    categories: Annotated[tuple[Name, ...], Field(min_length=1, max_length=200)]


class DistilReason(ContractModel):
    why: WhyRejected
    count: int


class DistilLengthOfPart(ContractModel):
    first: int
    """The number of its first prompt, counted from 1."""
    last: int
    typical: int


class DistilLengths(ContractModel):
    """Characters of the answers that the teacher finished."""

    answers: int
    typical: int
    """Half of them are shorter."""
    long: int
    """90 % of them are shorter."""
    parts: list[DistilLengthOfPart]
    """Equal parts of the run, from its first prompts to its last."""


class DistilAnswers(ContractModel):
    """How far the answers are, and what became of them. `kept` and the counts in `rejected` add
    up to `there`, and at the end to `total`."""

    total: int
    there: int
    kept: int
    rejected: list[DistilReason]
    with_reasoning: int
    prompts_without_answer: int
    input_tokens: BigInt
    output_tokens: BigInt
    cost_micros: BigInt | None
    currency: str | None
    lengths: DistilLengths | None
    experts: DistilExperts | None
    rows: RowsAdded | None
    """What went into the dataset. None until its draft is filled."""
    support: Mapping[CheckResult, int]
    """What the check against the passages found, by result."""
    left_to_check: int
    without_passage: int
    """Rows that cite no passage, so there was nothing to check."""
    can_go_on: bool
    can_use_answers_so_far: bool


class DistilAnswer(ContractModel):
    key: BigInt
    number: int
    """Of the prompt, counted from 1."""
    sample: int
    """Counted from 1."""
    prompt: str
    """The last message of the user."""
    answer: str
    characters: int
    teacher_id: str | None
    """Who wrote it. None when nobody was asked."""
    why: WhyRejected | None
    """None when the student learns from it."""
    detail: str | None


class DistilContradiction(ContractModel):
    """Two answers to nearly the same question, from two teachers. The student learns from both."""

    first: DistilAnswer
    second: DistilAnswer


class DistilContradictions(ContractModel):
    count: int
    items: list[DistilContradiction]
    """The first ones, without pairs of which one answer was left out since."""


class DistilAnswerPage(ContractModel):
    items: list[DistilAnswer]
    next_after: BigInt | None


class DistilLostPrompt(ContractModel):
    number: int
    prompt: str
    category: str | None
    reasons: list[DistilReason]


class DistilLostPrompts(ContractModel):
    items: list[DistilLostPrompt]
    next_after: int | None


class DistilRepairRef(ContractModel):
    """A later run that wins back general skills of this student."""

    id: Id
    name: str
    state: DistilState
    headline: str | None
    """What its report says. None before it has ended."""


class DistilReportView(ContractModel):
    """The four models side by side, and what the teacher cost."""

    report: DistilReport | None
    """None before the student has been trained, and for a repair."""
    repair: DistilRepairReport | None
    """Only for a run that wins back general skills."""
    general: DistilGeneral | None
    """General skills before and after a distillation. None when nobody has tested them, and for
    a repair, whose own report has them."""
    can_repair: bool
    repairs: list[DistilRepairRef]
    """The newest first."""
    teacher_cost: DistilTeacherCost
    teachers: list[DistilTeacherReport]
    """What each one did in each of its categories, when there are several."""
    can_do_without_ordinary: bool
    """The run waits for the ordinary fine-tune, and can end without it."""


class DistilGoOn(Choices):
    budget: Annotated[str, Field(max_length=20)] | None = None
    """A new amount for the whole run, such as "40.00". None leaves the budget as it is."""


# --- the start screen --------------------------------------------------------


@router.get("/lines")
def list_lines(project_id: Id) -> list[DistilLine]:
    """List the model lines of a project that a student can belong to."""
    return [
        DistilLine(id=line.id, name=line.name)
        for line in registry.get(Projects).list_lines(project_id)
    ]


@router.get("/options")
def get_options(project_id: Id, line_id: Id) -> DistilOptions:
    """Return the teachers, students and prompts that can be chosen. Models that cannot be
    chosen are in the list too, with the reason."""
    distill = service()
    planner = distill.planner
    default = registry.get(Catalogue).default_teacher(project_id=project_id, line_id=line_id)
    return DistilOptions(
        line_name=registry.get(Projects).get_line(line_id).name,
        teachers=planner.teachers(project_id, line_id),
        students=planner.students(project_id, line_id),
        judges=planner.judges(project_id, line_id),
        default_teacher_id=default.id if default else None,
        prompt_sets=[_set_view(one) for one in distill.prompts.of_line(line_id)],
        datasets=[
            DistilDataset(
                version_id=version.id,
                name=f"{version.dataset_name}, version {version.number}",
                rows=version.row_count,
            )
            for version in registry.get(Datasets).list_versions(project_id=project_id)
            if version.state is VersionState.FROZEN and version.line_id in (None, line_id)
        ],
        passage_groups=[
            PassageGroupView(category_id=one.category_id, name=one.name, passages=one.passages)
            for one in distill.prompts.groups(project_id)
        ],
        targets=[
            DistilTarget(id=target.id, name=target.name)
            for target in registry.get(Compute).targets()
        ],
        can_be_on_policy=on_policy_is_there(),
        defaults=DistilDefaults(
            on_policy=OnPolicy(),
            answers_per_prompt=DistilChoices.model_fields["answers_per_prompt"].default,
            longest_answer=DistilChoices.model_fields["longest_answer"].default,
            several_answers_temperature=SEVERAL_ANSWERS_TEMPERATURE,
            minimum_gap=DistilChoices.model_fields["minimum_gap"].default,
            longer_than_experts=DistilChoices.model_fields["longer_than_experts"].default,
            adapter=Adapter(),
            precision=Precision(),
            settings=Settings(),
            validation=Validation(),
            checkpoints=Checkpoints(),
            seed=DistilChoices.model_fields["seed"].default,
        ),
    )


# --- prompts -----------------------------------------------------------------

_ADDED = {"x-audit": ["distill.prompts_added"]}


@router.post("/prompt-sets/from-file", status_code=201, openapi_extra=_ADDED)
def add_prompts_from_file(body: NewPromptsFromFile) -> PromptSetView:
    """Read prompts from a file: .jsonl, .json, .csv, .tsv or .txt. Answers in it are not used."""
    try:
        content = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise PromptsError(
            "The file did not arrive complete.",
            code="distill.file_damaged",
            next_step="Choose the file again.",
        ) from None
    return _set_view(
        service().prompts.add_file(
            line_id=body.line_id, name=body.name, file_name=body.file_name, content=content
        )
    )


@router.post("/prompt-sets/from-dataset", status_code=201, openapi_extra=_ADDED)
def add_prompts_from_dataset(body: NewPromptsFromDataset) -> PromptSetView:
    """Take the questions of a frozen dataset version. The teacher writes new answers."""
    return _set_view(
        service().prompts.add_dataset(
            line_id=body.line_id, name=body.name, version_id=body.version_id
        )
    )


@router.post("/prompt-sets/general", openapi_extra={**_ADDED, "x-right": "build"})
def add_general_prompts(body: GeneralPrompts) -> PromptSetView:
    """Take the general questions that ship with the app, to win back general skills. A second
    call gives the same set."""
    return _set_view(service().prompts.add_general(line_id=body.line_id))


@router.post("/prompt-sets/from-passages", status_code=201, openapi_extra=_ADDED)
def add_prompts_from_passages(body: NewPromptsFromPassages) -> PromptSetView:
    """Make one prompt for each passage of the project, or of some categories or documents."""
    return _set_view(
        service().prompts.add_passages(
            line_id=body.line_id,
            name=body.name,
            instruction=body.instruction,
            category_ids=body.category_ids,
            document_ids=body.document_ids,
        )
    )


@router.get("/prompt-sets")
def list_prompt_sets(line_id: Id) -> list[PromptSetView]:
    """List the prompt sets of a model line, newest first."""
    return [_set_view(one) for one in service().prompts.of_line(line_id)]


@router.get("/prompt-sets/{set_id}/prompts")
def list_prompts(
    set_id: Id,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[PromptView]:
    """Show some prompts of a set. `after` is the number of the last one you have."""
    found = service().prompts.page(set_id, after=after - 1, limit=limit)
    return [
        PromptView(
            number=position + 1,
            messages=[{"role": m.role, "content": m.content} for m in prompt.messages],
            category=prompt.category,
            documents=list(dict.fromkeys(c.document_name for c in prompt.citations)),
        )
        for position, prompt in found
    ]


# --- plan and start ------------------------------------------------------------


@router.post("/plan", openapi_extra={"x-audit": "Changes nothing: it only calculates."})
def make_plan(body: DistilChoices) -> DistilPlan:
    """Say what would happen: what stands in the way, and one estimate for the teacher and the
    training. Nothing is started, sent or saved."""
    return service().planner.plan(body)


@router.post("/runs", status_code=201, openapi_extra={"x-audit": ["distill.run_started"]})
def create_distil_run(body: NewDistilRun) -> DistilRunView:
    """Start the distillation that the user confirmed after the plan was shown."""
    run = service().start_choices(body.choices, body.confirmed)
    return get_distil_run(run.id)


@router.post("/runs/from-file", status_code=201, openapi_extra={"x-audit": ["distill.run_started"]})
def create_distil_run_from_file(body: NewDistilRunFromFile) -> DistilRunView:
    """Start a distillation from the text of a run file."""
    run = service().launch(
        load_distil_file(body.run_file),
        project_id=body.project_id,
        line_id=body.line_id,
        accept_part=body.accept_part,
        override_reason=body.override_reason,
    )
    return get_distil_run(run.id)


@router.get("/runs")
def list_distil_runs(line_id: Id) -> list[DistilRunView]:
    """List the distillations of a model line, newest first."""
    return [_run_view(row) for row in service().rows(line_id)]


@router.get("/runs/{run_id}")
def get_distil_run(run_id: Id) -> DistilRunView:
    """Return one distillation with the step it is at."""
    return _run_view(service().row(run_id))


@router.get("/runs/{run_id}/file", response_class=PlainTextResponse)
def get_distil_run_file(run_id: Id) -> str:
    """Return the run file, to start the same distillation again."""
    return service().row(run_id).run_file


@router.post("/runs/{run_id}/cancel", openapi_extra={"x-audit": ["distill.run_cancelled"]})
def cancel_distil_run(run_id: Id) -> DistilRunView:
    """Stop a distillation. Answers that were paid for are kept."""
    service().cancel(run_id)
    return get_distil_run(run_id)


# --- the test of teacher and student ------------------------------------------------


@router.get("/runs/{run_id}/test")
def get_distil_test(run_id: Id) -> DistilTestView:
    """Return how the two tests go, and what their result means."""
    row = service().row(run_id)
    waits = row.state == DistilState.PAUSED and row.step == DistilStep.TEST
    result = DistilTestResult.model_validate(row.test_result) if row.test_result else None
    return DistilTestView(
        test_set_id=row.test_set_id,
        test_set_version=row.test_set_version,
        teacher=_test_run(row.teacher_test_id),
        student=_test_run(row.student_test_id),
        teachers=[
            DistilTeacherTest(
                name=one.name,
                categories=list(one.categories),
                for_the_rest=one.for_the_rest,
                test=_test_run(one.test_id),
            )
            for one in working(row)
            if row.teachers
        ],
        result=result,
        can_test_again=waits,
        can_be_overruled=waits and result is not None and result.outcome.can_be_overruled,
        overruled=_overruled(row),
    )


@router.post("/runs/{run_id}/test-again", openapi_extra={"x-audit": ["distill.tested_again"]})
def test_teacher_and_student_again(run_id: Id) -> DistilRunView:
    """Test both models again, with the test set as it is now."""
    service().test_again(run_id)
    return get_distil_run(run_id)


@router.post("/runs/{run_id}/categories", openapi_extra={"x-audit": ["distill.run_narrowed"]})
def distil_only_in(run_id: Id, body: DistilCategoryChoice) -> DistilRunView:
    """Go on with the prompts of some categories, in which the teacher is clearly better."""
    service().only_in(run_id, body.categories)
    return get_distil_run(run_id)


@router.post(
    "/runs/{run_id}/overrule",
    openapi_extra={"x-audit": ["distill.override_recorded", "distill.test_overruled"]},
)
def overrule_distil_test(run_id: Id, body: DistilOverrideInput) -> DistilRunView:
    """Go on although the test says no. It needs a name, a reason and a last day."""
    service().overrule(
        run_id, approver=body.approver, kind=body.kind, reason=body.reason, ends_on=body.ends_on
    )
    return get_distil_run(run_id)


@router.get("/overrides")
def list_distil_overrides(line_id: Id) -> list[DistilOverrideView]:
    """List who overruled a test in this model line, the newest first. Ended ones stay."""
    return [_override_view(one) for one in service().overrides(line_id)]


@router.post("/overrides/{override_id}/end", openapi_extra={"x-audit": ["distill.override_closed"]})
def end_distil_override(override_id: Id, body: DistilOverrideEnd) -> DistilOverrideView:
    """End an override before its last day. A distillation that is under way goes on."""
    return _override_view(service().decisions.end(override_id, body.reason))


# --- the answers of the teacher ---------------------------------------------------------


@router.get("/runs/{run_id}/answers")
def get_distil_answers(run_id: Id) -> DistilAnswers:
    """Return how many answers there are, and how many were rejected for which reason."""
    found = service()
    row = found.row(run_id)
    choice = load_distil_file(row.run_file).distillation
    counts, lengths = found.answers.counts(run_id), found.answers.lengths(run_id)
    support = _support(row)
    waits = row.state == DistilState.PAUSED
    return DistilAnswers(
        total=choice.prompts.use * choice.answers_per_prompt,
        there=counts.there,
        kept=counts.kept,
        rejected=_reasons(counts.rejected),
        with_reasoning=counts.with_reasoning,
        prompts_without_answer=found.answers.count_without_answer(run_id),
        input_tokens=counts.input_tokens,
        output_tokens=counts.output_tokens,
        cost_micros=counts.cost_micros,
        currency=counts.currency,
        lengths=None
        if lengths is None
        else DistilLengths(
            answers=lengths.answers,
            typical=lengths.typical,
            long=lengths.long,
            parts=[
                DistilLengthOfPart(first=one.first + 1, last=one.last + 1, typical=one.typical)
                for one in lengths.parts
            ],
        ),
        experts=_experts(row, choice),
        rows=None if row.rows_added is None else RowsAdded.model_validate(row.rows_added),
        support={} if support is None else support.results,
        left_to_check=0 if support is None else support.waiting,
        without_passage=0 if support is None else support.without_passage,
        can_go_on=waits and row.step != DistilStep.TEST and row.code != NOTHING_LEFT,
        can_use_answers_so_far=waits and row.step == DistilStep.ANSWERS and counts.kept > 0,
    )


@router.get("/runs/{run_id}/answers/list")
def list_distil_answers(
    run_id: Id,
    kept: bool | None = None,
    why: WhyRejected | None = None,
    first: Annotated[int, Query(ge=1)] = 1,
    last: Annotated[int | None, Query(ge=1)] = None,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 20,
) -> DistilAnswerPage:
    """List answers of the teacher: those that are kept, or those that were left out for one
    reason or for any. `first` and `last` are numbers of prompts. For the next page, give
    `next_after` as `after`."""
    found = service()
    row = found.row(run_id)
    page = found.answers.page(
        run_id,
        kept=kept,
        why=why,
        first=first - 1,
        last=None if last is None else last - 1,
        after=after,
        limit=limit,
    )
    return DistilAnswerPage(
        items=_answers(row, page), next_after=page[-1].key if len(page) == limit else None
    )


@router.get("/runs/{run_id}/answers/contradictions", openapi_extra={"x-right": "read_content"})
def list_distil_contradictions(run_id: Id) -> DistilContradictions:
    """List pairs of answers in which two teachers say different things to nearly the same
    question. Both are in the dataset, and nobody has decided who is right."""
    found = service()
    row = found.row(run_id)
    pairs = [Contradiction.model_validate(one) for one in row.contradictions or ()]
    wanted = {place for pair in pairs for place in (pair.first, pair.second)}
    kept = [one for one in found.answers.some(run_id, wanted) if one.why is None]
    shown = {(one.place, one.sample): one for one in kept}
    answers = dict(zip(shown, _answers(row, kept), strict=True))
    return DistilContradictions(
        count=0
        if row.rows_added is None
        else RowsAdded.model_validate(row.rows_added).contradictions,
        items=[
            DistilContradiction(first=answers[pair.first], second=answers[pair.second])
            for pair in pairs
            if pair.first in answers and pair.second in answers
        ],
    )


@router.get("/runs/{run_id}/answers/prompts-without-answer")
def list_prompts_without_answer(
    run_id: Id,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 20,
) -> DistilLostPrompts:
    """List the prompts for which no answer is left. `after` is the number of the last one."""
    found = service()
    row = found.row(run_id)
    page = found.answers.without_answer(run_id, after=after - 1, limit=limit)
    prompts = found.prompts.at(row.prompt_set_id, {place for place, _ in page})
    return DistilLostPrompts(
        items=[
            DistilLostPrompt(
                number=place + 1,
                prompt=prompts[place].messages[-1].content,
                category=prompts[place].category,
                reasons=_reasons(reasons),
            )
            for place, reasons in page
        ],
        next_after=page[-1][0] + 1 if len(page) == limit else None,
    )


@router.get("/runs/{run_id}/answers/prompts-without-answer/file", response_class=PlainTextResponse)
def get_prompts_without_answer(run_id: Id) -> str:
    """Return these prompts as a .jsonl file. An expert can answer them, or they can be added
    again as prompts for another teacher."""
    found = service()
    row = found.row(run_id)
    places = [place for place, _ in found.answers.without_answer(run_id)]
    prompts = found.prompts.at(row.prompt_set_id, places)
    texts = [prompts[place] for place in places]
    return "".join(as_line(it) for it in texts if it.messages[-1].content != TAKEN_OUT)


@router.post("/runs/{run_id}/pause", openapi_extra={"x-audit": ["distill.run_paused"]})
def pause_distil_run(run_id: Id) -> DistilRunView:
    """Pause while the teacher answers. Answers that have arrived are kept."""
    service().pause(run_id)
    return get_distil_run(run_id)


@router.post(
    "/runs/{run_id}/go-on",
    openapi_extra={
        "x-audit": [
            "distill.run_resumed",
            "distill.budget_changed",
            "distill.rejected_answers_accepted",
        ]
    },
)
def go_on_with_distil_run(run_id: Id, body: DistilGoOn) -> DistilRunView:
    """Go on with a run that waits: after a pause, with a higher budget, or although more than
    half of the answers were rejected."""
    service().go_on(run_id, budget=body.budget)
    return get_distil_run(run_id)


@router.post(
    "/runs/{run_id}/use-answers-so-far", openapi_extra={"x-audit": ["distill.stopped_asking"]}
)
def use_answers_so_far(run_id: Id) -> DistilRunView:
    """Ask the teacher no more, and make the dataset from the answers that are there."""
    service().use_what_is_there(run_id)
    return get_distil_run(run_id)


# --- the training with a teacher that scores --------------------------------------------------


@router.get("/runs/{run_id}/scoring", openapi_extra={"x-right": "look"})
def get_distil_scoring(run_id: Id) -> DistilScoring | None:
    """Return how often the student agrees with its teacher while it learns, and the GPU time of
    both. Nothing for a run with written answers, and before its training has started."""
    return scoring_of(service().row(run_id))


# --- the report --------------------------------------------------------------------------


@router.get("/runs/{run_id}/report", openapi_extra={"x-right": "look"})
def get_distil_report(run_id: Id) -> DistilReportView:
    """Compare the student with the teacher, the untuned student and an ordinary fine-tune, on
    the same test. Also return what the teacher itself cost."""
    found = service()
    row = found.row(run_id)
    return DistilReportView(
        report=found.comparison.report(row),
        repair=found.comparison.repair_report(row),
        general=found.comparison.general(row),
        can_repair=found.repair_offer_problem(row) is None,
        repairs=[
            DistilRepairRef(
                id=one.id,
                name=one.name,
                state=DistilState(one.state),
                headline=None if one.report is None else one.report["headline"],
            )
            for one in found.repairs_of(run_id)
        ],
        teacher_cost=teacher_cost(row),
        teachers=report_of_each(row, found.answers),
        can_do_without_ordinary=found.waits_for_the_ordinary_one(row),
    )


@router.get("/runs/{run_id}/repair", openapi_extra={"x-right": "look"})
def get_distil_repair_offer(run_id: Id) -> DistilRepairOffer:
    """Say whether the general skills of this student can be won back, and with which choices the
    form begins. Nothing is changed."""
    found = service()
    row = found.row(run_id)
    return offer_of(row, found.repair_offer_problem(row))


@router.post(
    "/runs/{run_id}/without-ordinary",
    openapi_extra={"x-audit": ["distill.ordinary_left_out"], "x-right": "build"},
)
def do_without_ordinary_run(run_id: Id) -> DistilRunView:
    """Do not wait for the ordinary fine-tune. The report compares the other three."""
    service().without_the_ordinary_one(run_id)
    return get_distil_run(run_id)


# --- what the screens get --------------------------------------------------------


def _reasons(counts: Mapping[WhyRejected, int]) -> list[DistilReason]:
    return [DistilReason(why=why, count=count) for why, count in counts.items()]


def _experts(row: RunRow, choice: Distillation) -> DistilExperts | None:
    if choice.experts is None:
        return None
    try:
        return experts_view(service().experts.summary(choice.experts, row.project_id), choice)
    except (DatasetsError, ExpertsError):  # Somebody deleted the version in the meantime.
        return None


def _support(row: RunRow) -> SupportCounts | None:
    if row.rows_added is None or row.dataset_version_id is None:
        return None
    try:
        return registry.get(Datasets).support_result(row.dataset_version_id)
    except DatasetsError:
        return None


def _test_run(run_id: str | None) -> DistilTestRun | None:
    run = test_as_it_is(run_id)
    if run is None:
        return None
    return DistilTestRun(
        run_id=run.id,
        state=run.state,
        cases_done=run.cases_done,
        cases_total=run.cases_total,
        waits_for=run.failure_reason,
    )


def _overruled(row: RunRow) -> DistilOverrideView | None:
    """The decision that let this run go on. It can be one of the fit check."""
    if row.override_id is None:
        return None
    mine = service().decisions.get(row.override_id)
    if mine is not None:
        return _override_view(mine)
    fit = registry.get(Fit)
    for one in fit.overrides(row.line_id):
        if one.id == row.override_id:
            return _override_view(one, active=fit.active_override(row.line_id) == one)
    return None


def _override_view(
    one: DistilOverride | FitOverride, *, active: bool | None = None
) -> DistilOverrideView:
    mine = isinstance(one, DistilOverride)
    return DistilOverrideView(
        id=one.id,
        overrules=one.overrules.value,
        approver=one.approver,
        kind=one.kind,
        reason=one.reason,
        created_at=one.created_at,
        ends_on=one.ends_on,
        closed_because=one.closed_because,
        counts_now=service().decisions.counts(one)
        if isinstance(one, DistilOverride)
        else bool(active),
        from_fit_check=not mine,
    )


def _answers(row: RunRow, page: Sequence[AnswerRow]) -> list[DistilAnswer]:
    prompts = service().prompts.at(row.prompt_set_id, {one.place for one in page})
    return [
        DistilAnswer(
            key=one.key,
            number=one.place + 1,
            sample=one.sample + 1,
            prompt=prompts[one.place].messages[-1].content,
            answer=one.text,
            characters=one.characters,
            teacher_id=(one.written_with or {}).get("model_id"),
            why=None if one.why is None else WhyRejected(one.why),
            detail=one.detail,
        )
        for one in page
    ]


def _set_view(one: PromptSet) -> PromptSetView:
    # The most common spelling is the one that is shown.
    names: dict[str, str] = {}
    counts: Counter[str] = Counter()
    for name, count in sorted(
        service().prompts.categories(one.id).items(), key=lambda it: (-it[1], it[0])
    ):
        counts[names.setdefault(same_category(name), name)] += count
    return PromptSetView(
        id=one.id,
        name=one.name,
        source=one.source,
        count=one.count,
        found=one.found,
        left_out=[PromptsLeftOut(reason=why, count=count) for why, count in one.left_out.items()],
        problems=list(one.problems),
        categories=[
            PromptCategory(name=name, prompts=count) for name, count in counts.most_common()
        ],
        created_at=one.created_at,
    )


def _run_view(row: RunRow) -> DistilRunView:
    values: dict[str, Any] = {
        name: getattr(row, name) for name in DistilRunView.model_fields if hasattr(row, name)
    }
    return DistilRunView.model_validate(
        {
            **values,
            "teachers": [
                DistilRunTeacher.model_validate(it.model_dump()) for it in teachers_of(row)
            ],
            "prompts": row.estimate["teacher"]["prompts"],
            "headline": None if row.report is None else row.report["headline"],
        }
    )

"""Routes of `distill`. The app adds `/api/v1/distill` in front of each path."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse
from pydantic import Field

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.datasets import Datasets, VersionState
from nx_engine.contracts.distill import (
    DistilOverride,
    DistilState,
    DistilStep,
    load_distil_file,
)
from nx_engine.contracts.evaluation import EvaluationRun, RunState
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
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .choices import SEVERAL_ANSWERS_TEMPERATURE, Choices, DistilChoices
from .flow import tests_of
from .gap import DistilTestResult
from .models import RunRow
from .money import DistilEstimate
from .plan import DistilModelOption, DistilPlan
from .prompts import MAX_FILE_BYTES, PromptsError, PromptSource, WhyLeftOut
from .service import service
from .sets import PromptSet

router = APIRouter()

_MAX_BASE64 = MAX_FILE_BYTES * 4 // 3 + 8

Name = Annotated[str, Field(min_length=1, max_length=200)]


class DistilLine(ContractModel):
    id: Id
    name: str


class PromptsLeftOut(ContractModel):
    reason: WhyLeftOut
    count: int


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
    adapter: Adapter
    precision: Precision
    settings: Settings
    validation: Validation
    checkpoints: Checkpoints
    seed: int


class DistilOptions(ContractModel):
    """What the start screen begins with."""

    line_name: str
    teachers: list[DistilModelOption]
    students: list[DistilModelOption]
    default_teacher_id: str | None
    prompt_sets: list[PromptSetView]
    datasets: list[DistilDataset]
    passage_groups: list[PassageGroupView]
    targets: list[DistilTarget]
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


class DistilRunView(ContractModel):
    id: Id
    project_id: Id
    line_id: Id
    name: str
    teacher_id: str
    teacher_name: str
    student_id: str
    student_name: str
    prompts: int
    state: DistilState
    step: DistilStep
    code: str | None
    reason: str | None
    next_step: str | None
    dataset_version_id: Id | None
    training_run_id: Id | None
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
        defaults=DistilDefaults(
            answers_per_prompt=DistilChoices.model_fields["answers_per_prompt"].default,
            longest_answer=DistilChoices.model_fields["longest_answer"].default,
            several_answers_temperature=SEVERAL_ANSWERS_TEMPERATURE,
            minimum_gap=DistilChoices.model_fields["minimum_gap"].default,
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
    teacher, student = tests_of(row)
    waits = row.state == DistilState.PAUSED and row.step == DistilStep.TEST
    result = DistilTestResult.model_validate(row.test_result) if row.test_result else None
    return DistilTestView(
        test_set_id=row.test_set_id,
        test_set_version=row.test_set_version,
        teacher=_test_run(teacher),
        student=_test_run(student),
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


# --- what the screens get --------------------------------------------------------


def _test_run(run: EvaluationRun | None) -> DistilTestRun | None:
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


def _set_view(one: PromptSet) -> PromptSetView:
    return PromptSetView(
        id=one.id,
        name=one.name,
        source=one.source,
        count=one.count,
        found=one.found,
        left_out=[PromptsLeftOut(reason=why, count=count) for why, count in one.left_out.items()],
        problems=list(one.problems),
        created_at=one.created_at,
    )


def _run_view(row: RunRow) -> DistilRunView:
    values: dict[str, Any] = {
        name: getattr(row, name) for name in DistilRunView.model_fields if hasattr(row, name)
    }
    return DistilRunView.model_validate(
        {**values, "prompts": row.estimate["teacher"]["prompts"], "estimate": row.estimate}
    )

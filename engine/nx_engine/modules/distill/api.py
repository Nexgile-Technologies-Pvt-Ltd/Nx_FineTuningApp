"""Routes of `distill`. The app adds `/api/v1/distill` in front of each path."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse
from pydantic import Field

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.datasets import Datasets, VersionState
from nx_engine.contracts.distill import DistilState, DistilStep, load_distil_file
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
    test_data_checked: bool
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


# --- what the screens get --------------------------------------------------------


def _set_view(one: PromptSet) -> PromptSetView:
    return PromptSetView(
        id=one.id,
        name=one.name,
        source=one.source,
        count=one.count,
        found=one.found,
        left_out=[PromptsLeftOut(reason=why, count=count) for why, count in one.left_out.items()],
        problems=list(one.problems),
        test_data_checked=one.test_data_checked,
        created_at=one.created_at,
    )


def _run_view(row: RunRow) -> DistilRunView:
    values: dict[str, Any] = {
        name: getattr(row, name) for name in DistilRunView.model_fields if hasattr(row, name)
    }
    return DistilRunView.model_validate(
        {**values, "prompts": row.estimate["teacher"]["prompts"], "estimate": row.estimate}
    )

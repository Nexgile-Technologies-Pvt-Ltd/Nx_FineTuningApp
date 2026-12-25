"""Routes for the test of the graders of reinforcement tuning (TRN-13)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from pydantic import Field

from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .graders import MAX_EXAMPLES, TRICK_WORDS, GraderTest, PersonExample, Source, Trick
from .service import service

router = APIRouter()


class ExampleBody(ContractModel):
    answer: Annotated[str, Field(max_length=20_000)]
    good: bool
    """True when the graders have to pass it."""
    question: Annotated[str, Field(max_length=20_000)] | None = None
    """Left out: the question of the first dataset row."""
    reference: Annotated[str, Field(max_length=20_000)] | None = None
    """Left out: the answer of that row."""


class GraderTestBody(ContractModel):
    project_id: Id
    line_id: Id
    test_set_id: Id
    test_set_version: Annotated[int, Field(ge=1)] | None = None
    """Left out: the newest version."""
    dataset_version_id: Id
    """The dataset of the run. Its rows give the right answers and the questions of the tricks."""
    examples: Annotated[list[ExampleBody], Field(max_length=MAX_EXAMPLES)] = Field(
        default_factory=list
    )


class OutcomeView(ContractModel):
    source: Source
    should_pass: bool
    label: str
    """What it is, such as "An empty answer". Empty for the answers of the dataset."""
    trick: Trick | None
    question: str
    answer: str
    reference: str
    passed: bool | None
    """None: the graders could not decide. That never counts as passed."""
    reason: str
    as_expected: bool


class TestProblemView(ContractModel):
    code: str
    detail: str
    next_step: str


class GraderTestView(ContractModel):
    id: Id
    project_id: Id
    line_id: Id
    test_set_id: Id
    test_set_version: int
    test_set_name: str
    dataset_version_id: Id
    passed: bool
    problems: list[TestProblemView]
    outcomes: list[OutcomeView]
    judge_models: list[str]
    """Models that the graders ask. Each answer of a run then costs a call of each."""
    tricks: list[str]
    """The words of every planted trick, also those that the graders caught."""
    made_by: str
    made_at: UtcDatetime
    grader: dict[str, object]
    """What a run file names under `stages[].grader`, after a test that passed."""


class GraderTestList(ContractModel):
    items: list[GraderTestView]


@router.post(
    "/graders/tests",
    status_code=201,
    openapi_extra={"x-right": "build", "x-audit": ["training.grader_tested"]},
)
def test_graders(body: GraderTestBody) -> GraderTestView:
    """Give the graders of a test set right answers, bad answers and planted tricks, and keep
    what they said. Reinforcement tuning may start only after a test that passed. A judge model
    costs what each call costs."""
    test = service().graders.run(
        project_id=body.project_id,
        line_id=body.line_id,
        test_set_id=body.test_set_id,
        test_set_version=body.test_set_version,
        dataset_version_id=body.dataset_version_id,
        examples=[
            PersonExample(
                answer=one.answer, good=one.good, question=one.question, reference=one.reference
            )
            for one in body.examples
        ],
    )
    return view(test)


@router.get("/graders/tests", openapi_extra={"x-right": "read_content"})
def list_grader_tests(line_id: Id) -> GraderTestList:
    """The tests of the graders of a model line, the newest first."""
    return GraderTestList(items=[view(test) for test in service().graders.of_line(line_id)])


@router.get("/graders/tests/{test_id}", openapi_extra={"x-right": "read_content"})
def get_grader_test(test_id: Id) -> GraderTestView:
    """One test of the graders, with every answer, what the graders said, and why."""
    return view(service().graders.get(test_id))


def view(test: GraderTest) -> GraderTestView:
    return GraderTestView(
        id=test.id,
        project_id=test.project_id,
        line_id=test.line_id,
        test_set_id=test.test_set_id,
        test_set_version=test.test_set_version,
        test_set_name=test.test_set_name,
        dataset_version_id=test.dataset_version_id,
        passed=test.passed,
        problems=[
            TestProblemView(code=one.code, detail=one.detail, next_step=one.next_step)
            for one in test.problems
        ],
        outcomes=[
            OutcomeView(
                source=one.example.source,
                should_pass=one.example.should_pass,
                label=one.example.label,
                trick=one.example.trick,
                question=one.example.question,
                answer=one.example.answer,
                reference=one.example.reference,
                passed=one.passed,
                reason=one.reason,
                as_expected=one.as_expected,
            )
            for one in test.outcomes
        ],
        judge_models=list(test.judge_models),
        tricks=list(TRICK_WORDS.values()),
        made_by=test.made_by,
        made_at=test.made_at,
        grader={
            "test_set_id": test.test_set_id,
            "test_set_version": test.test_set_version,
            "test_id": test.id,
        },
    )

"""What the two comparisons answer."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from nx_engine.contracts.evaluation import Difference
from nx_engine.core.types import BigInt, ContractModel, UtcDatetime


class Missing(ContractModel):
    """Why something is not there, and what helps."""

    reason: str
    next_step: str | None = None
    screen_path: str | None = None


class TestUsed(ContractModel):
    """The cases that every model in the comparison answered."""

    __test__ = False  # Not a test class, although pytest would think so.

    id: str
    name: str
    version: int
    included_blind: bool


class Share(ContractModel):
    """How many cases passed, with the 95% range that `evaluation` worked out."""

    cases: int
    passed: int
    rate: float | None
    low: float | None
    high: float | None


# --- Precisions -----------------------------------------------------------------------------------


class BuildState(StrEnum):
    TESTED = "tested"
    TESTING = "testing"
    NOT_TESTED = "not_tested"
    OTHER_TEST = "other_test"
    """It answered other cases, so its scores cannot stand beside the others."""
    FAILED = "failed"


class BuildSlice(ContractModel):
    """One category of a build, and against the original on the same cases."""

    name: str
    score: Share
    enough_cases: bool
    change: float | None = Field(
        description="Its rate minus that of the original. Empty for the original."
    )
    difference: Difference | None


class BuildSpeed(ContractModel):
    tokens_per_second: float
    device: str
    measured_at: UtcDatetime


class BuildColumn(ContractModel):
    version_id: str
    name: str = Field(description='For example "v3".')
    bits: int
    method: str | None
    is_original: bool
    state: BuildState
    reason: str | None = Field(description="Why there is no score.")
    run_id: str | None = Field(description="The test that its scores come from, or that runs now.")
    tested_at: UtcDatetime | None
    score: Share | None
    difference: Difference | None = Field(description="All cases, against the original.")
    change: float | None
    slices: list[BuildSlice]
    memory_bytes: BigInt | None
    memory_is_measured: bool
    speed: BuildSpeed | None


class Original(ContractModel):
    """A version that has smaller builds."""

    version_id: str
    name: str
    builds: int


class Precisions(ContractModel):
    line_id: str
    originals: list[Original] = Field(description="The newest first.")
    version_id: str | None = Field(description="The original that is shown.")
    test: TestUsed | None = Field(description="Empty as long as no build was tested.")
    builds: list[BuildColumn] = Field(description="The original first, then fewer bits.")
    nothing: Missing | None
    is_sample_data: bool


# --- A student and its teacher --------------------------------------------------------------------


class Agreement(ContractModel):
    """What both made of the same cases. The four numbers add up to `cases`."""

    cases: int
    both_right: int
    both_wrong: int
    only_student: int = Field(description="The student was right, and the teacher was wrong.")
    only_teacher: int


class AgreementSlice(Agreement):
    name: str
    enough_cases: bool


class LearningStep(ContractModel):
    """One check during the training, with answers that the student did not learn from."""

    step: int
    likelihood: float = Field(
        description="How likely the student finds each token of the teacher's answers. It is the "
        "geometric mean, so 1 means that it would write the same."
    )
    is_result: bool = Field(description="The student that was kept is the one of this step.")


class TokenStep(ContractModel):
    step: int
    same: float = Field(
        description="The share of tokens where student and teacher have the same first choice."
    )
    is_result: bool = Field(description="The student of this step was kept.")


class Distillation(ContractModel):
    id: str
    name: str
    created_at: UtcDatetime


class StudentAndTeacher(ContractModel):
    line_id: str
    runs: list[Distillation] = Field(description="The distillations of the line, newest first.")
    run_id: str | None
    student: str | None
    student_version_id: str | None
    teacher: str | None
    test: TestUsed | None
    overall: Agreement | None
    slices: list[AgreementSlice]
    student_run_id: str | None = Field(description="The test of the student.")
    teacher_run_id: str | None
    no_cases: Missing | None = Field(description="Why the answers cannot be compared.")
    training_run_id: str | None
    held_back_rows: int | None = Field(description="How many answers each check used.")
    has_expert_rows: bool = Field(description="Answers that people wrote are among them.")
    steps: list[LearningStep]
    no_steps: Missing | None
    has_token_scores: bool = Field(
        description="Whether the teacher says how likely it finds each token."
    )
    token_steps: list[TokenStep]
    is_sample_data: bool

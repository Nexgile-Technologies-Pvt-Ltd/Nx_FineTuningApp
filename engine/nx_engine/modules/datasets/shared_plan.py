"""What the review by several experts knows: its plan, its answers and what it shows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from nx_engine.contracts.datasets import DatasetsError
from nx_engine.contracts.security import Person
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets.agreement import Agreement, Unclear
from nx_engine.modules.datasets.models import SharedPlanRecord
from nx_engine.modules.datasets.review import ReviewDecision, Rubric

if TYPE_CHECKING:
    from nx_engine.modules.datasets.trail import RowDetails

# Below this many rows, one answer changes the measure a lot, and the screen says so (proposed).
FEW_ROWS = 20

type PersonId = Annotated[str, StringConstraints(min_length=1, max_length=100)]


class ItemState(StrEnum):
    """How far a row is."""

    OPEN = "open"
    """Answers are missing."""
    AGREED = "agreed"
    DISPUTED = "disputed"
    """The answers differ, and a third person has to decide."""
    DECIDED = "decided"
    GONE = "gone"
    """The row was changed or taken out before all answers were there."""
    CLOSED = "closed"
    """Another round began before all answers were there."""


class TaskState(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    MOVED = "moved"
    """Another person has it now."""
    CLOSED = "closed"


class AgreementState(StrEnum):
    NOT_STARTED = "not_started"
    WAITING = "waiting"
    """Answers or decisions are missing."""
    GREW = "grew"
    """Many rows came in after the sample was taken."""
    BELOW = "below"
    """The experts agree less than the minimum."""
    ALLOWED = "allowed"
    """Below the minimum, and a person allowed it, because the measure misleads here."""
    MET = "met"


class SharedPlanCategory(ContractModel):
    category: str | None = Field(description="Empty for rows without a category")
    experts: tuple[PersonId, ...] = Field(min_length=2, max_length=50)


class SharedPlan(ContractModel):
    """Who judges what, and how much the experts must agree. The numbers are proposed."""

    categories: tuple[SharedPlanCategory, ...] = Field(min_length=1, max_length=200)
    deciders: tuple[PersonId, ...] = Field(
        min_length=1, max_length=50, description="Who decides when two experts disagree"
    )
    reviewers: int = Field(default=2, ge=2, le=5, description="How many experts judge each row")
    rows: int = Field(default=30, ge=5, le=500, description="How many rows of each category")
    days: int = Field(default=7, ge=1, le=90, description="How long an expert has for a row")
    minimum: float = Field(
        default=0.667, ge=0, le=1, description="The lowest Krippendorff's alpha for a release"
    )

    @model_validator(mode="after")
    def _once(self) -> Self:
        names = [it.category for it in self.categories]
        if len(set(names)) < len(names):
            raise ValueError("A category is in the plan twice.")
        for people in (self.deciders, *(it.experts for it in self.categories)):
            if len(set(people)) < len(people):
                raise ValueError("A person is in a list twice.")
        return self


class NewSharedAnswer(ContractModel):
    decision: ReviewDecision = Field(description="accept or reject. An edit is for the decision")
    points: list[int] = Field(
        default_factory=list,
        max_length=9,
        description="The points of the rubric that the row does not meet, counted from 1",
    )
    comment: str = Field(default="", max_length=2000)
    seconds: float = Field(ge=0, le=86_400, description="How long the row was on the screen")

    @model_validator(mode="after")
    def _no_edit(self) -> Self:
        if self.decision is ReviewDecision.EDIT:
            raise ValueError("An expert accepts or rejects a row.")
        return self


class SharedReviewNotPossibleError(DatasetsError):
    code = "datasets.shared_review_not_possible"


class NoSharedTaskError(DatasetsError):
    code = "datasets.no_shared_task"
    status = 404


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanView:
    # None when nobody has made one, or when it was switched off.
    plan: SharedPlan | None
    version: int
    created_by: str | None
    created_at: datetime | None
    # Everybody who may review in this project. Empty in the desktop app.
    people: tuple[Person, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CategoryView:
    category: str | None
    state: AgreementState
    # In the version now.
    rows: int
    # In the sample, without rows that were changed or taken out.
    sample: int = 0
    # Tasks without an answer, how many of them are late, and how many nobody can take.
    waiting: int = 0
    late: int = 0
    nobody: int = 0
    # Rows that wait for a third person.
    disputed: int = 0
    agreement: Agreement = field(default_factory=Agreement)
    started_at: datetime | None = None
    # The number of the version whose round counts, when it is an earlier one.
    from_version: int | None = None
    # Earlier rounds of this version, the oldest first.
    earlier: tuple[Agreement, ...] = ()
    allowed_reason: str | None = None
    allowed_by: str | None = None
    allowed_at: datetime | None = None

    @property
    def few(self) -> bool:
        return 0 < self.agreement.rows < FEW_ROWS


@dataclass(frozen=True, slots=True, kw_only=True)
class ExpertView:
    name: str
    open: int
    late: int
    answered: int
    due_at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class UnclearView:
    text: str
    found: Unclear


@dataclass(frozen=True, slots=True, kw_only=True)
class SharedStatus:
    """Numbers only. What an expert answered is not in it."""

    plan: SharedPlan | None
    categories: tuple[CategoryView, ...] = ()
    # Categories with rows and without experts.
    without_plan: tuple[str | None, ...] = ()
    experts: tuple[ExpertView, ...] = ()
    unclear: tuple[UnclearView, ...] = ()
    # The rubric was changed after the round, so its unclear points may be better now.
    old_rubric: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Started:
    rows: int
    # Rows that were passed over, because too few experts may judge them.
    passed_over: int


@dataclass(frozen=True, slots=True, kw_only=True)
class MyTask:
    row_id: str
    # True when this person decides, because the experts disagree.
    decides: bool = False
    due_at: datetime | None = None
    late: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class MyTasks:
    tasks: tuple[MyTask, ...]
    # How many rows of this version they have judged.
    answered: int


@dataclass(frozen=True, slots=True, kw_only=True)
class GivenAnswer:
    decision: ReviewDecision
    # In the words of the rubric.
    points: tuple[str, ...]
    comment: str


@dataclass(frozen=True, slots=True, kw_only=True)
class MyRow:
    task: MyTask
    details: RowDetails
    rubric: Rubric
    # Only for the person who decides. Without names, so that the reasons count.
    answers: tuple[GivenAnswer, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class MyWork:
    version_id: str
    dataset_name: str
    number: int
    open: int
    late: int
    to_decide: int
    due_at: datetime | None


def settings_of(found: SharedPlanRecord | None) -> SharedPlan | None:
    if found is None or found.settings is None:
        return None
    return SharedPlan.model_validate_json(found.settings)


def named(category: str | None) -> str:
    return "Rows without a category" if category is None else f"“{category}”"

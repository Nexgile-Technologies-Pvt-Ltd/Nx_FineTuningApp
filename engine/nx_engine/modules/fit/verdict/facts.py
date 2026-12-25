"""Everything that a verdict rests on. It is saved with the verdict, so that anybody can check it."""

from __future__ import annotations

from datetime import date
from enum import StrEnum

from pydantic import Field

from nx_engine.core.types import BigInt, ContractModel, Id, Money

from ..estimate.payback import FitOutcome
from ..options.compare import FitOptionKind

# --- What only a person knows ------------------------------------------------------------------------


class FitNarrowness(StrEnum):
    """How many kinds of work the task holds."""

    ONE = "one"
    FEW = "few"
    MANY = "many"
    UNKNOWN = "unknown"


class FitFactChange(StrEnum):
    """How often the facts change that the answers rest on."""

    STABLE = "stable"
    SLOW = "slow"  # a few times a year
    FAST = "fast"  # every month or more often
    UNKNOWN = "unknown"


class FitAnswerForm(StrEnum):
    """What the answers look like."""

    FIXED = "fixed"  # a label, a number, or the same fields each time
    SIMILAR = "similar"  # text with the same parts in the same order
    FREE = "free"
    UNKNOWN = "unknown"


class FitYesNo(StrEnum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class FitRulesState(StrEnum):
    """Whether people agree on what a right answer is."""

    SETTLED = "settled"
    CHANGING = "changing"
    UNKNOWN = "unknown"


class FitTaskAnswers(ContractModel):
    """The short questions. "Unknown" is always allowed, and it leads to "not yet"."""

    narrowness: FitNarrowness = FitNarrowness.UNKNOWN
    facts: FitFactChange = FitFactChange.UNKNOWN
    form: FitAnswerForm = FitAnswerForm.UNKNOWN
    citation: FitYesNo = Field(
        default=FitYesNo.UNKNOWN, description="Each answer has to name its source."
    )
    per_person: FitYesNo = Field(
        default=FitYesNo.UNKNOWN, description="The right answer depends on who is asking."
    )
    rules: FitRulesState = FitRulesState.UNKNOWN


# --- What the app finds by itself --------------------------------------------------------------------


class FitOptionState(StrEnum):
    PASSES = "passes"
    FAILS = "fails"
    TOO_FEW_CASES = "too_few_cases"
    NO_RESULT = "no_result"  # it still runs, or it broke
    SKIPPED = "skipped"  # it could not be tested
    SWITCHED_OFF = "switched_off"  # somebody left it out, with a reason


class FitOptionFact(ContractModel):
    """One of the cheaper options, as it was tested."""

    key: str
    kind: FitOptionKind
    label: str
    model_id: str | None
    prompt: str | None = Field(default=None, description="The name of the prompt.")
    state: FitOptionState
    passed: int = 0
    cases: int = 0
    why: str = Field(default="", description="Why there is no result, or what the rules said.")
    cost_per_1000: Money | None = None


class FitTestFact(ContractModel):
    """The test of the cheaper options."""

    id: Id
    test_set_name: str
    test_set_version: int
    running: bool
    newer_version: int | None = Field(description="Of the test set, when it changed since then.")
    options: list[FitOptionFact]


class FitTestSetFact(ContractModel):
    name: str
    version: int
    cases: int = Field(description="Open cases. The hidden ones are for a release.")


class FitExamplesFact(ContractModel):
    dataset_version_id: Id
    name: str
    usable: int = Field(description="Without test rows and answers that failed their check.")
    rows: int


class FitEstimateFact(ContractModel):
    id: Id
    outcome: FitOutcome
    headline: str
    detail: str
    next_step: str
    replaces: str | None
    volume: BigInt | None
    break_even: BigInt | None
    break_even_text: str | None
    changed_since: list[str]


class FitRivalFact(ContractModel):
    """The cheapest model that passes, at the price of the estimate's mix of tokens."""

    model_id: str
    label: str
    break_even: BigInt | None = Field(description="Tokens a month. Empty means never.")
    price: str
    per_million: Money | None = Field(
        default=None, description="The same price as a number. Older answers do not have it."
    )


class FitModelRole(StrEnum):
    REPLACED = "replaced"  # does the work today
    BASE = "base"  # the tuned model is built on it


class FitModelFact(ContractModel):
    """A model that the answer rests on, as the catalogue described it then."""

    role: FitModelRole
    model_id: str
    name: str
    revision: str | None = Field(description="The fixed commit of its files.")
    retires_on: date | None = Field(description="The day on which its provider ends it.")


class FitTeacherFact(ContractModel):
    """A larger model that passes, and whether its licence lets it teach."""

    model_id: str
    label: str
    allowed: bool
    reason: str


class FitTunedFact(ContractModel):
    """The best tuned version on the same version of the test set, if there is one."""

    label: str
    passed: int
    cases: int


class FitNewFactsFact(ContractModel):
    """The newest probe in which most rows taught facts that the base model does not know (FIT-13)."""

    probe_id: str
    dataset_name: str
    model_name: str
    percent: float = Field(description="Of the rows with a result.")
    sure: bool = Field(description="The whole 95% interval lies above the limit.")


class FitFacts(ContractModel):
    owner: str
    answers: FitTaskAnswers
    examples: FitExamplesFact | None = None
    test_set: FitTestSetFact | None = None
    test: FitTestFact | None = None
    estimate: FitEstimateFact | None = None
    rival: FitRivalFact | None = None
    teacher: FitTeacherFact | None = None
    tuned: FitTunedFact | None = None
    models: list[FitModelFact] | None = Field(
        default=None, description="Empty in answers from before the app kept this."
    )
    new_facts: FitNewFactsFact | None = None


class FitLimits(ContractModel):
    """The limits of the rules. A project can set its own."""

    usable_examples: int = Field(
        default=100, ge=1, le=1_000_000, description="Fewer than this gives “not yet”."
    )
    test_cases: int = Field(
        default=30, ge=1, le=1_000_000, description="A smaller test set proves nothing."
    )

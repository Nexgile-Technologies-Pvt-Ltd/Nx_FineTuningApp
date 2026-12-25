"""What the model catalogue and the licence gate offer to other modules.

Owner: dev12 (E12). Plain Python on purpose: this file imports nothing outside
the standard library, so every module can use it before the rest is installed.

The two calls most modules need::

    entry = catalogue.get_model("qwen3.8-27b")
    decision = catalogue.licence_check(entry.id, Purpose.TEACHER, line_id=line_id)
    if not decision.allowed:
        show(decision.reason, decision.next_step)

An unknown model, or a model with unknown terms, is always refused.
This gate is not legal advice, and every screen that shows it says so.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

NOT_LEGAL_ADVICE = (
    "This check follows the terms as we read them on the date shown. It is not legal advice."
)


class Purpose(StrEnum):
    """Why a model is used. The licence gate answers for exactly one of these."""

    BASE = "base"
    """The model is downloaded, tuned or served."""

    TEACHER = "teacher"
    """Its answers or token scores become training data."""

    JUDGE_SHAPING = "judge_shaping"
    """Its scores filter, rank or change training data. Checked like a teacher (CAT-5)."""

    JUDGE_REPORTING = "judge_reporting"
    """Its output is only measured or shown, and never reaches training data.

    Use this for judges that report a score, for reference answers and for fit tests.
    """


class ModelKind(StrEnum):
    OPEN_WEIGHTS = "open_weights"
    """Weights that can be downloaded, from the installed catalogue."""

    HOSTED = "hosted"
    """Reached only through a provider's service."""

    IMPORTED = "imported"
    """Open weights that the user imported (E12.2)."""

    TUNED = "tuned"
    """A version from our own registry, built on another entry."""


class LicenceClass(StrEnum):
    """How the gate treats a licence. The licence name itself is in `Licence.name`."""

    PERMISSIVE = "permissive"
    CONDITIONAL = "conditional"
    """Allowed after the user confirms a condition, such as a revenue limit."""

    RESTRICTED = "restricted"
    """Training on output is limited. Needs a legal approval as teacher or shaping judge."""

    UNKNOWN = "unknown"


class DecisionCode(StrEnum):
    """The stable codes of `LicenceDecision.code`."""

    ALLOWED = "allowed"
    UNKNOWN_MODEL = "unknown_model"
    UNKNOWN_TERMS = "unknown_terms"
    BLOCKED_BY_RULE = "blocked_by_rule"
    CONDITION_NOT_CONFIRMED = "condition_not_confirmed"
    APPROVAL_NEEDED = "approval_needed"
    APPROVAL_ENDED = "approval_ended"
    NO_WEIGHTS = "no_weights"
    """A hosted model cannot be tuned or served here."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Fact[T]:
    """One fact with the place and the day it was read. `value=None` means "unknown"."""

    value: T | None = None
    source_url: str | None = None
    read_on: date | None = None
    note: str | None = None

    @property
    def known(self) -> bool:
        return self.value is not None

    def __str__(self) -> str:
        return "unknown" if self.value is None else str(self.value)


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceCondition:
    """Something the user has to confirm before use, such as a revenue limit."""

    id: str
    text: str
    source_url: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Licence:
    """The licence of one part of a model, or the terms of a hosted service."""

    name: str
    """An SPDX identifier where one exists, for example `Apache-2.0`."""

    licence_class: LicenceClass
    version: str
    """The version or effective date of the text. Stored with every generated row (DAT-11)."""

    url: str
    read_on: date
    conditions: tuple[LicenceCondition, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelEntry:
    """One model in the catalogue. Facts that nobody could check are "unknown"."""

    id: str
    name: str
    kind: ModelKind
    publisher: Fact[str]
    origin_country: Fact[str]
    """ISO 3166-1 alpha-2 code of the publisher's home country."""

    parameters: Fact[int]
    active_parameters: Fact[int]
    """Differs from `parameters` only for mixture-of-experts models."""

    context_length: Fact[int]
    """Tokens."""

    download_bytes: Fact[int]
    """Size of the safetensors files."""

    weights_licence: Licence | None
    """None means unknown, and the gate refuses it."""

    code_licence: Licence | None = None
    """Only set when it differs from the licence of the weights."""

    repository: str | None = None
    revision: str | None = None
    """The fixed commit that was checked."""

    base_model_id: str | None = None
    """For tuned models: the entry that this one was built on."""

    trained_on_restricted_output: Fact[bool] = Fact()
    """Whether the publisher says that a restricted model's output was used."""

    retires_on: Fact[date] = Fact()
    sample_data: bool = False
    """True for made-up entries from the fake."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceStep:
    """One link in the chain from a tuned model down to its first base model."""

    model_id: str
    model_name: str
    weights_licence: Licence | None
    code_licence: Licence | None


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenceDecision:
    """The answer of the gate. `code` is stable, `reason` and `next_step` are for people."""

    allowed: bool
    code: DecisionCode
    model_id: str
    purpose: Purpose
    reason: str
    next_step: str
    provider: str | None = None
    terms_name: str | None = None
    terms_version: str | None = None
    terms_url: str | None = None
    terms_read_on: date | None = None
    approval_id: str | None = None
    approved_by: str | None = None
    approval_ends_on: date | None = None
    unconfirmed_conditions: tuple[LicenceCondition, ...] = ()
    checked_at: datetime | None = None
    note: str = NOT_LEGAL_ADVICE


class UnknownModelError(LookupError):
    """No entry with this ID. The gate answers "no" for it instead of raising."""

    code = "catalogue.unknown_model"
    next_step = "Pick a model from the catalogue, or import it first."

    def __init__(self, model_id: str) -> None:
        self.model_id = model_id
        self.detail = f"The model “{model_id}” is not in the catalogue."
        super().__init__(self.detail)


@runtime_checkable
class Catalogue(Protocol):
    """The interface. `nx_engine.fakes.catalogue.FakeCatalogue` is a working stand-in."""

    def get_model(self, model_id: str) -> ModelEntry:
        """Return one entry. Raises `UnknownModelError`."""
        ...

    def list_models(self, *, project_id: str | None = None) -> Sequence[ModelEntry]:
        """Return every entry that the rules of this project do not block, sorted by ID."""
        ...

    def licence_check(
        self,
        model_id: str,
        purpose: Purpose,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
    ) -> LicenceDecision:
        """Say whether this model may be used for this purpose. Never raises for an unknown model.

        Pass `project_id` and `line_id` whenever you have them. Rules belong to a project and
        approvals can belong to one line, so leaving them out can only give a stricter answer.
        """
        ...

    def licence_chain(self, model_id: str) -> tuple[LicenceStep, ...]:
        """Return the licence of each step, starting with the model itself."""
        ...

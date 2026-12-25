"""What the ``fit`` module offers the other modules: the verdict, and whether a run may start.

Owner: dev6. Import from here only, never from ``nx_engine.modules.fit``.

Before you start a tuning or distillation run, ask once::

    fit.may_start(line_id, RunKind.TUNE).require()

It raises ``RunBlockedError`` when the last verdict is a form of "no" and nobody has overruled it.
A run that is already going is never stopped by this.

For the evidence pack, take ``latest_verdict(line_id)`` and ``overrides(line_id)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from nx_engine.core.errors import AppError

#: Topics on ``core.events``. The data holds line_id and verdict_id or override_id.
VERDICT_DECIDED = "fit.verdict_decided"
OVERRIDE_CHANGED = "fit.override_changed"


class FitError(AppError):
    """A refusal a person can act on: a stable code, a plain sentence and a next step."""

    title = "The fit check refused this"

    def __init__(self, code: str, detail: str, next_step: str, *, status: int = 422) -> None:
        super().__init__(detail, next_step=next_step, code=f"fit.{code}")
        self.status = status


class FitAnswer(StrEnum):
    """The seven verdicts in section 2 of docs/requirements.md. The first five are a "no"."""

    IMPROVE_PROMPT = "improve_prompt"
    USE_RETRIEVAL = "use_retrieval"
    USE_SMALLER_MODEL = "use_smaller_model"
    NO_PAYBACK = "no_payback"
    NOT_YET = "not_yet"
    DISTIL = "distil"
    FINE_TUNE = "fine_tune"

    @property
    def is_no(self) -> bool:
        return self not in (FitAnswer.DISTIL, FitAnswer.FINE_TUNE)


Verdict = FitAnswer
"""The name to use. In the API description the type is `FitAnswer`, because other modules have a
`Verdict` too, and two types with one name get long names there."""


class FitRuleOutcome(StrEnum):
    PASSED = "passed"  # nothing here speaks against tuning
    FAILED = "failed"
    UNKNOWN = "unknown"  # nobody could answer it. This leads to "not yet", never to a guess


Outcome = FitRuleOutcome
"""The name to use, as with `Verdict`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RuleFinding:
    """One written rule and what it found."""

    rule: str
    """A stable name, such as ``enough_examples``."""
    title: str
    """The rule in words, such as "At least 100 usable examples"."""
    outcome: Outcome
    detail: str
    """What was found, in one sentence with the number."""
    value: str | None = None
    limit: str | None = None
    points_to: Verdict | None = None
    """The verdict that this rule asks for. ``None`` when it passed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class NextStep:
    text: str
    action: str
    """A stable name that the screen turns into a button, such as ``open_prompt_test``."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FitVerdict:
    """A saved, dated answer. It never changes, and only a newer one can replace it."""

    id: str
    line_id: str
    verdict: Verdict
    decided_at: datetime
    rules_version: str
    headline: str
    """The answer in one plain sentence."""
    decided_by: RuleFinding
    """The rule that decided."""
    findings: tuple[RuleFinding, ...]
    """Every rule in its fixed order, with its value."""
    next_step: NextStep
    missing: tuple[str, ...] = ()
    """For "not yet": what would change the answer."""
    warnings: tuple[str, ...] = ()
    changed_since: tuple[str, ...] = ()
    """What changed after the verdict, such as a price. Not empty means: check again."""

    @property
    def is_no(self) -> bool:
        return self.verdict.is_no


class OverrideReason(StrEnum):
    """Why somebody goes on in spite of a "no"."""

    PRIVACY = "privacy"
    SPEED = "speed"
    CONTROL = "control"
    COST = "cost"  # the person expects other numbers than the estimate
    OTHER = "other"


@dataclass(frozen=True, slots=True, kw_only=True)
class Override:
    """A named person overrules a "no" until a date (FIT-12). It stays on the record."""

    id: str
    line_id: str
    overrules: Verdict
    """It counts only against this answer. Another "no" needs another decision."""
    verdict_id: str | None = None
    estimate_id: str | None = None
    """The estimate that the person saw, when that was the reason for the "no"."""
    approver: str
    kind: OverrideReason
    reason: str
    created_at: datetime
    ends_on: date
    """The last day on which it counts, in UTC."""
    closed_at: datetime | None = None
    closed_because: str | None = None


MAX_OVERRIDE_DAYS = 90
"""The longest time that an override can last (proposed), as for the gates of a release."""


class RunKind(StrEnum):
    TUNE = "tune"
    DISTIL = "distil"


@dataclass(frozen=True, slots=True, kw_only=True)
class StartDecision:
    """May a run start? ``reason`` and ``next_step`` are written for the user."""

    allowed: bool
    code: str
    """``fits``, ``overruled``, ``verdict_is_no``, ``no_verdict`` or ``override_ended``. When the
    verdict was a "yes" and a newer estimate shows no saving: ``saving_unknown``,
    ``saving_uncertain`` or ``no_saving``."""
    reason: str
    next_step: str = ""
    verdict_id: str | None = None
    override_id: str | None = None
    estimate_id: str | None = None
    """Keep it with the run, so that the estimate can be compared with the real cost later."""
    notes: tuple[str, ...] = ()
    """Worth showing, but no reason to stop, such as "The estimate is out of date"."""

    def require(self) -> StartDecision:
        """This decision, or ``RunBlockedError`` when the run may not start."""
        if not self.allowed:
            raise RunBlockedError(self)
        return self


class RunBlockedError(FitError):
    def __init__(self, decision: StartDecision) -> None:
        super().__init__(decision.code, decision.reason, decision.next_step, status=403)
        self.decision = decision


@runtime_checkable
class Fit(Protocol):
    @property
    def is_sample_data(self) -> bool:
        """True for the stand-in."""
        ...

    def may_start(self, line_id: str, kind: RunKind) -> StartDecision:
        """May a run of this kind start now? Without any verdict the answer is no (FIT-5)."""
        ...

    def latest_verdict(self, line_id: str) -> FitVerdict | None: ...

    def verdicts(self, line_id: str) -> tuple[FitVerdict, ...]:
        """All verdicts of a line, the newest first."""
        ...

    def active_override(self, line_id: str) -> Override | None:
        """Show it on every screen of the line."""
        ...

    def overrides(self, line_id: str) -> tuple[Override, ...]:
        """All overrides of a line, ended and closed ones too, the newest first."""
        ...

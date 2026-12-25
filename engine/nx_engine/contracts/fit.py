"""What the ``fit`` module offers the other modules: the verdict, and whether a run may start.

Owner: dev6. Import from here only, never from ``nx_engine.modules.fit``.

Before you start a tuning or distillation run, ask once::

    fit.may_start(line_id, RunKind.TUNE).require()

It raises ``RunBlockedError`` when the last verdict is a form of "no" and nobody has overruled it.
A run that is already going is never stopped by this.

For the evidence pack, take ``latest_verdict(line_id)`` and ``overrides(line_id)``.

A saving is measured against ``baseline(line_id)``: what the work cost before, with the prices of that
day. Without a baseline, report no saving.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

from nx_engine.contracts.pricing import Money
from nx_engine.core.errors import AppError

#: Topics on ``core.events``. The data holds line_id and verdict_id or override_id.
VERDICT_DECIDED = "fit.verdict_decided"
OVERRIDE_CHANGED = "fit.override_changed"
#: The app looked at a line again, or somebody has seen what it found. The data holds line_id and
#: check_id.
LINE_CHECKED = "fit.line_checked"
#: The data holds line_id and baseline_id.
BASELINE_FROZEN = "fit.baseline_frozen"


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


@dataclass(frozen=True, slots=True, kw_only=True)
class CostBaseline:
    """What a task cost before a tuned model took it over (FIT-7). It never changes. A line can get
    a newer one, and the older ones stay."""

    id: str
    line_id: str
    number: int
    """1 is the first baseline of the line."""
    frozen_at: datetime
    frozen_by: str
    reason: str
    """Why a newer one was needed. Empty for the first one."""

    model: str
    """The model that did the work, as the price book names it."""
    path: str
    """How it was bought."""
    currency: str
    input_micros: int
    """For 1M tokens, like the next two."""
    cached_input_micros: int | None
    """None: no price for cached input was known, so it counts at the full rate."""
    output_micros: int
    price_id: str
    source_url: str | None
    read_on: date

    tokens_per_month: int
    input_share: Decimal
    cached_share_of_input: Decimal
    volume_note: str
    """Where the volume comes from."""
    cost_per_month: Money
    """These tokens at these rates."""

    def cost_in_picos(self, *, input_tokens: int, cached_tokens: int, output_tokens: int) -> int:
        """What other tokens would have cost with this model and these rates. Exact, in millionths of
        a micro-unit. ``cached_tokens`` is a part of ``input_tokens``."""
        if not 0 <= cached_tokens <= input_tokens or output_tokens < 0:
            raise ValueError("cached_tokens is a part of input_tokens, and nothing is below zero")
        cached = self.input_micros if self.cached_input_micros is None else self.cached_input_micros
        return (
            (input_tokens - cached_tokens) * self.input_micros
            + cached_tokens * cached
            + output_tokens * self.output_micros
        )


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

    def check_again(self, line_id: str, *, because: str) -> FitVerdict | None:
        """Work out the answer of a line again now, because something was found elsewhere, such as
        a base model that is good enough without tuning. ``because`` is one sentence for the
        history and the alert.

        It counts as done by the app, not by a person. None when the line has no answer yet, is
        archived, or when no new answer could be worked out: the history then says why.
        """
        ...

    def verdicts(self, line_id: str) -> tuple[FitVerdict, ...]:
        """All verdicts of a line, the newest first."""
        ...

    def active_override(self, line_id: str) -> Override | None:
        """Show it on every screen of the line."""
        ...

    def overrides(self, line_id: str) -> tuple[Override, ...]:
        """All overrides of a line, ended and closed ones too, the newest first."""
        ...

    def baseline(self, line_id: str) -> CostBaseline | None:
        """The newest frozen baseline, or None. Then no saving can be reported."""
        ...

    def baselines(self, line_id: str) -> tuple[CostBaseline, ...]:
        """All of them, the newest first."""
        ...

"""May a run start? It follows the saved answers, and an override of a named person (FIT-5, FIT-6)."""

from __future__ import annotations

from dataclasses import dataclass, replace

from nx_engine.contracts.fit import Override, StartDecision, Verdict

from .estimate.payback import FitOutcome
from .estimate.result import FitEstimate
from .overrides import REASON_WORDS, Overrides

_CODES = {
    FitOutcome.UNKNOWN: "saving_unknown",
    FitOutcome.UNCERTAIN: "saving_uncertain",
    FitOutcome.DOES_NOT_PAY: "no_saving",
}


@dataclass(frozen=True, slots=True)
class No:
    """An answer that somebody may overrule."""

    verdict: Verdict
    decision: StartDecision


def from_estimate(estimate: FitEstimate | None) -> StartDecision | No:
    if estimate is None:
        return StartDecision(
            allowed=False,
            code="no_estimate",
            reason="Nobody has worked out yet whether tuning pays back for this task.",
            next_step="Open the fit check of this model line and save an estimate.",
        )
    result = estimate.result
    notes = ("The estimate is out of date.", *estimate.changed_since)
    decision = StartDecision(
        allowed=result.outcome is FitOutcome.PAYS,
        code="fits",
        reason=result.headline,
        estimate_id=estimate.id,
        notes=notes if estimate.changed_since else (),
    )
    if decision.allowed:
        return decision
    reason = f"{result.headline} {result.detail}".strip()
    if result.outcome is FitOutcome.UNKNOWN:
        reason = f"It is not known whether tuning pays back. {reason}"
    no = replace(decision, code=_CODES[result.outcome], reason=reason, next_step=result.next_step)
    verdict = Verdict.NOT_YET if result.outcome is FitOutcome.UNKNOWN else Verdict.NO_PAYBACK
    return No(verdict, no)


def with_override(no: No, line_id: str, overrides: Overrides) -> StartDecision:
    """The same "no", or a "yes" because a named person has overruled exactly this answer."""
    against_it = [one for one in overrides.of_line(line_id) if one.overrules is no.verdict]
    active = next((one for one in against_it if overrides.counts(one)), None)
    if active is not None:
        return replace(
            no.decision,
            allowed=True,
            code="overruled",
            reason=_overruled(active),
            next_step="",
            override_id=active.id,
            notes=(no.decision.reason, *no.decision.notes),
        )
    ended = next((one for one in against_it if one.closed_at is None), None)
    if ended is not None:
        return replace(
            no.decision,
            code="override_ended",
            reason=f"The override of {ended.approver} ended on {ended.ends_on}. "
            f"{no.decision.reason}",
            next_step=f"{no.decision.next_step} Or let a named person overrule it again.",
            override_id=ended.id,
        )
    return no.decision


def _overruled(override: Override) -> str:
    return (
        f"{override.approver} has overruled the “no” until {override.ends_on}, because of "
        f"{REASON_WORDS[override.kind]}: {override.reason}"
    )

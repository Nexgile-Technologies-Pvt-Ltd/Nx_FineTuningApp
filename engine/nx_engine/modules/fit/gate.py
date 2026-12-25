"""May a run start? It follows the saved answers, and an override of a named person (FIT-5, FIT-6)."""

from __future__ import annotations

from dataclasses import dataclass, replace

from nx_engine.contracts.fit import FitVerdict, Override, StartDecision, Verdict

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


def from_verdict(verdict: FitVerdict | None, estimate: FitEstimate | None) -> StartDecision | No:
    if verdict is None:
        return StartDecision(
            allowed=False,
            code="no_verdict",
            reason="Nobody has checked yet whether tuning is worth it for this task.",
            next_step="Open the fit check of this model line and answer the questions.",
        )
    outdated = ("The answer is out of date.", *verdict.changed_since)
    decision = StartDecision(
        allowed=not verdict.is_no,
        code="verdict_is_no" if verdict.is_no else "fits",
        reason=f"{verdict.headline} {verdict.decided_by.detail}".strip()
        if verdict.is_no
        else verdict.headline,
        next_step=verdict.next_step.text if verdict.is_no else "",
        verdict_id=verdict.id,
        estimate_id=estimate.id if estimate else None,
        notes=outdated if verdict.changed_since else (),
    )
    if not decision.allowed:
        return No(verdict.verdict, decision)
    if estimate is None or estimate.result.outcome is FitOutcome.PAYS:
        return decision
    return _without_saving(decision, estimate)


def _without_saving(decision: StartDecision, estimate: FitEstimate) -> No:
    """The answer was yes, and an estimate that is newer shows no saving (FIT-6)."""
    result = estimate.result
    reason = f"{result.headline} {result.detail}".strip()
    if result.outcome is FitOutcome.UNKNOWN:
        reason = f"It is not known whether tuning pays back. {reason}"
    no = replace(
        decision,
        allowed=False,
        code=_CODES[result.outcome],
        reason=reason,
        next_step=result.next_step,
    )
    unknown = result.outcome is FitOutcome.UNKNOWN
    return No(Verdict.NOT_YET if unknown else Verdict.NO_PAYBACK, no)


def with_override(no: No, line_id: str, overrides: Overrides) -> StartDecision:
    """The same "no", or a "yes" because a named person has overruled exactly this answer."""
    against_it = [one for one in overrides.of_line(line_id) if one.overrules is no.verdict]
    active = next((one for one in against_it if overrides.counts(one)), None)
    if active is not None:
        overruled = _overruled(active)
        return replace(
            no.decision,
            allowed=True,
            code="overruled",
            reason=overruled,
            next_step="",
            override_id=active.id,
            notes=(overruled, no.decision.reason, *no.decision.notes),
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

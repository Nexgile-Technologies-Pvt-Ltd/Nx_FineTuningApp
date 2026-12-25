"""Keep, retune or stop tuning? The rules, in this order:

1. An untuned model passes the policy of the model line and is not clearly worse than the live
   version: tuning is not needed any more.
2. A candidate on a new base model passes, and is clearly better than the live version, or equally
   good and clearly cheaper: tune on that model from now on.
3. Otherwise the live version stays.

Nothing here reads, stores or asks a model.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from nx_engine.contracts.evaluation import (
    Assessment,
    Difference,
    EvaluationRun,
    GateResult,
    Rule,
    RuleStatus,
)
from nx_engine.core.types import Money

from .records import RetestModel, RetestNumbers, RetestOutcome

MOST_ERRORS = 0.05
"""With a larger share of errors the result says nothing (proposed)."""

CHEAPER = 0.80
"""An equally good candidate is worth it when its answers cost at most this share (proposed)."""

NOT_SEEN = "The hidden part of the test set was not looked at."


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    outcome: RetestOutcome | None
    """None: nothing could be tested."""

    headline: str
    detail: str
    next_step: str
    best: RetestModel | None = None


def numbers(run: EvaluationRun, judged: Assessment | GateResult) -> RetestNumbers:
    """What a finished test run says, by the policy of the model line."""
    score = run.score
    cases, passed, errors = (score.cases, score.passed, score.errors) if score else (0, 0, 0)
    live = run.against_live.comparison if run.against_live and run.against_live.available else None
    if live is not None and live.difference is Difference.NOT_COMPARABLE:
        live = None
    passes, why = _passes(run, judged)
    if cases == 0 or errors > MOST_ERRORS * cases:
        passes, why = None, f"{errors} of {cases} cases ended in an error, so this says nothing."
    spent = run.performance
    cost = None
    if spent.cost_per_1000_cases_micros is not None and spent.currency is not None:
        cost = Money(amount_micros=spent.cost_per_1000_cases_micros, currency=spent.currency)
    interval = score.interval if score else None
    change = live.interval if live else None
    return RetestNumbers(
        run_id=run.id,
        cases=cases,
        passed=passed,
        errors=errors,
        rate=passed / cases if cases else 0.0,
        low=interval.low if interval else None,
        high=interval.high if interval else None,
        passes=passes,
        why=why,
        saw_blind=run.included_blind,
        difference=live.difference if live else None,
        change=live.change if live else None,
        change_low=change.low if change else None,
        change_high=change.high if change else None,
        cost_per_1000=cost,
        p95_ms=spent.latency_p95_ms,
    )


def _passes(run: EvaluationRun, judged: Assessment | GateResult) -> tuple[bool | None, str]:
    failed = [rule for rule in judged.rules if rule.status is RuleStatus.FAILED]
    if failed:
        return False, failed[0].detail or failed[0].title
    if judged.passed:
        return True, ""
    open_rules = [rule for rule in judged.rules if not rule.is_ok]
    if not run.included_blind and any(rule.rule is Rule.BLIND_SET for rule in open_rules):
        return None, NOT_SEEN  # Others can be open too: nobody tested its safety yet.
    return None, (open_rules[0].detail or open_rules[0].title) if open_rules else judged.summary


def is_worth_a_look(found: RetestNumbers) -> bool:
    """Only a candidate that no rule refuses so far may use up a look at the hidden part. An
    untuned model never does: `evaluation` does not ask for it."""
    return found.why == NOT_SEEN and found.difference is not Difference.WORSE


def decide(models: Sequence[RetestModel], live_name: str) -> Verdict:
    good = [one for one in models if one.untuned and is_good(one.untuned)]
    if good:
        best = max(good, key=lambda one: one.untuned.rate if one.untuned else 0.0)
        return _stop_tuning(best, live_name)
    better = [one for one in models if one.tuned and _is_worth_it(one)]
    if better:
        best = max(better, key=lambda one: one.tuned.rate if one.tuned else 0.0)
        return _retune(best, live_name)
    return _keep(models, live_name)


def is_good(found: RetestNumbers) -> bool:
    return found.passes is True and found.difference is not Difference.WORSE


def _is_worth_it(one: RetestModel) -> bool:
    found = one.tuned
    if found is None or found.passes is False or found.cases == 0:
        return False
    if found.passes is None and found.errors > MOST_ERRORS * found.cases:
        return False
    if found.difference is Difference.BETTER:
        return True
    return found.difference is Difference.NO_CLEAR_DIFFERENCE and _is_cheaper(one)


def _is_cheaper(one: RetestModel) -> bool:
    found, live = one.tuned, one.live_cost
    if found is None or found.cost_per_1000 is None or live is None:
        return False
    if found.cost_per_1000.currency != live.currency or live.amount_micros <= 0:
        return False
    return found.cost_per_1000.amount_micros <= CHEAPER * live.amount_micros


def _stop_tuning(best: RetestModel, live_name: str) -> Verdict:
    found = best.untuned
    assert found is not None
    return Verdict(
        outcome=RetestOutcome.STOP_TUNING,
        headline=f"{best.model_name} is good enough without tuning.",
        detail=f"It passed {_share(found)} and every rule of this model line. {_against(found, live_name)}",
        next_step="Look at the fit check. The live version goes on until somebody decides.",
        best=best,
    )


def _retune(best: RetestModel, live_name: str) -> Verdict:
    found = best.tuned
    assert found is not None
    name = best.version_name or "The candidate"
    why = (
        f"{name}, tuned on {best.model_name}, is better than {live_name}."
        if found.difference is Difference.BETTER
        else f"{name}, tuned on {best.model_name}, is as good as {live_name} and costs less."
    )
    left = f" {found.why}" if found.passes is None and found.why else ""
    return Verdict(
        outcome=RetestOutcome.RETUNE,
        headline=why,
        detail=f"It passed {_share(found)}. {_against(found, live_name)}{left}",
        next_step=f"Open {name}, finish its tests and ask for its release. Nothing goes live from "
        "here.",
        best=best,
    )


def _keep(models: Sequence[RetestModel], live_name: str) -> Verdict:
    tested = [one for one in models if one.untuned or one.tuned]
    if not tested:
        reasons = [one.not_tested or one.not_tuned or "" for one in models]
        return Verdict(
            outcome=None,
            headline="No new model could be tested.",
            detail=" ".join(dict.fromkeys(reason for reason in reasons if reason)),
            next_step="Look at the reason beside each model, then test again.",
        )
    without_tuning = not any(one.tuned for one in tested)
    return Verdict(
        outcome=RetestOutcome.KEEP,
        headline=f"Keep {live_name}. No new model is a clear step forward.",
        detail=" ".join(_sentence(one, live_name) for one in tested),
        next_step="Test again and tune a candidate on a new model, or wait for newer models."
        if without_tuning
        else "Look again when newer models are there.",
    )


def _sentence(one: RetestModel, live_name: str) -> str:
    parts = []
    if one.untuned:
        parts.append(f"{one.model_name} without tuning passed {_share(one.untuned)}.")
        if one.untuned.why:
            parts.append(one.untuned.why)
    if one.tuned:
        name = one.version_name or "The candidate"
        parts.append(f"{name}, tuned on it, passed {_share(one.tuned)}.")
        parts.append(_against(one.tuned, live_name))
    return " ".join(part for part in parts if part)


def _share(found: RetestNumbers) -> str:
    return f"{found.passed:,} of {found.cases:,} cases"


def _against(found: RetestNumbers, live_name: str) -> str:
    match found.difference:
        case Difference.BETTER:
            words = f"It is clearly better than {live_name}"
        case Difference.WORSE:
            words = f"It is clearly worse than {live_name}"
        case Difference.NO_CLEAR_DIFFERENCE:
            words = f"There is no clear difference to {live_name}"
        case Difference.NOT_ENOUGH_CASES:
            return f"There are too few cases to compare it with {live_name}."
        case _:
            return f"It could not be compared with {live_name}."
    if found.change is None:
        return f"{words}."
    return f"{words} ({found.change * 100:+.1f} points)."

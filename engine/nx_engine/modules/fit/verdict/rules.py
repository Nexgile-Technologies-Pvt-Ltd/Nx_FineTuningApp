"""The written rules behind the verdict (FIT-1, FIT-2, FIT-9, FIT-10).

No language model, no clock and no storage: the same facts always give the same answer. The table
in docs/decisions/E06.5.md shows the rules in their order. Raise ``RULES_VERSION`` with each change
that can change an answer.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from nx_engine.contracts.fit import NextStep, Outcome, RuleFinding, Verdict
from nx_engine.core.types import ContractModel

from ..estimate import words
from ..estimate.payback import FitOutcome
from ..options.compare import FitOptionKind
from .facts import (
    FitAnswerForm,
    FitFactChange,
    FitFacts,
    FitLimits,
    FitNarrowness,
    FitOptionFact,
    FitOptionState,
    FitRulesState,
    FitYesNo,
)

RULES_VERSION = "2"

#: When rules point to different verdicts, the first of these counts. It is the order of the table
#: "The seven verdicts" in docs/requirements.md.
ORDER = (
    Verdict.IMPROVE_PROMPT,
    Verdict.USE_RETRIEVAL,
    Verdict.USE_SMALLER_MODEL,
    Verdict.NO_PAYBACK,
    Verdict.NOT_YET,
    Verdict.DISTIL,
    Verdict.FINE_TUNE,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Checked:
    """What one rule found, and what would change it."""

    outcome: Outcome
    detail: str
    points_to: Verdict | None = None
    value: str | None = None
    limit: str | None = None
    fix: NextStep | None = None


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    title: str
    check: Callable[[FitFacts, FitLimits], Checked]


class FitScore(ContractModel):
    """One of the four things that FIT-1 scores. The rules decide, and the points only explain."""

    name: str
    points: int | None
    """From 0 (speaks against tuning) to 2 (speaks for it). None when nobody knows."""
    detail: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Decision:
    verdict: Verdict
    headline: str
    decided_by: RuleFinding
    findings: tuple[RuleFinding, ...]
    next_step: NextStep
    missing: tuple[str, ...]
    warnings: tuple[str, ...]
    scores: tuple[FitScore, ...]


def decide(facts: FitFacts, limits: FitLimits) -> Decision:
    checked = [(rule, rule.check(facts, limits)) for rule in RULES]
    findings = tuple(_finding(rule, found) for rule, found in checked)
    against = [
        (found, finding)
        for (_, found), finding in zip(checked, findings, strict=True)
        if found.points_to is not None
    ]
    if against:
        # `min` keeps the first one, so the order of the rules decides between equals
        found, decided_by = min(against, key=lambda one: _rank(one[0]))
        verdict = found.points_to or Verdict.NOT_YET
        next_step = found.fix or _TRAIN
    else:
        verdict, next_step = Verdict.FINE_TUNE, _TRAIN
        decided_by = _tuning_fits(facts)
        findings = (*findings, decided_by)
    missing = tuple(
        dict.fromkeys(
            found.fix.text
            for found, _ in against
            if found.points_to is Verdict.NOT_YET and found.fix is not None
        )
    )
    return Decision(
        verdict=verdict,
        headline=_headline(verdict, facts, missing),
        decided_by=decided_by,
        findings=findings,
        next_step=next_step,
        missing=missing if verdict is Verdict.NOT_YET else (),
        warnings=tuple(_warnings(facts)),
        scores=tuple(_scores(facts)),
    )


def _rank(found: Checked) -> tuple[int, bool]:
    """Within one verdict, something that is known to be wrong says more than an unknown."""
    place = ORDER.index(found.points_to) if found.points_to else len(ORDER)
    return place, found.outcome is Outcome.UNKNOWN


def _finding(rule: Rule, found: Checked) -> RuleFinding:
    return RuleFinding(
        rule=rule.name,
        title=rule.title,
        outcome=found.outcome,
        detail=found.detail,
        value=found.value,
        limit=found.limit,
        points_to=found.points_to,
    )


# --- the three ways in which a rule can end


def _fine(detail: str, value: str | None = None, limit: str | None = None) -> Checked:
    return Checked(outcome=Outcome.PASSED, detail=detail, value=value, limit=limit)


def _no(
    verdict: Verdict,
    detail: str,
    fix: NextStep,
    value: str | None = None,
    limit: str | None = None,
) -> Checked:
    return Checked(
        outcome=Outcome.FAILED, detail=detail, points_to=verdict, value=value, limit=limit, fix=fix
    )


def _unknown(detail: str, fix: NextStep) -> Checked:
    """Nobody knows. That is never a guess, and always "not yet"."""
    return Checked(outcome=Outcome.UNKNOWN, detail=detail, points_to=Verdict.NOT_YET, fix=fix)


_TRAIN = NextStep(text="Start a training run.", action="open_training")
_TEST = NextStep(
    text="Test the cheaper options on the test set of this model line.", action="open_options"
)
_WAIT = NextStep(text="Wait for the test of the cheaper options.", action="open_options")


def _ask(text: str) -> NextStep:
    return NextStep(text=text, action="open_questions")


# --- the cheaper options


def _options(facts: FitFacts, *kinds: FitOptionKind) -> list[FitOptionFact]:
    return [one for one in facts.test.options if one.kind in kinds] if facts.test else []


def _state(option: FitOptionFact, facts: FitFacts, limits: FitLimits) -> FitOptionState:
    """A result counts only when the test set is large enough and has not changed since then."""
    if option.state not in (FitOptionState.PASSES, FitOptionState.FAILS):
        return option.state
    if facts.test is None or facts.test.newer_version is not None:
        return FitOptionState.NO_RESULT
    return option.state if option.cases >= limits.test_cases else FitOptionState.TOO_FEW_CASES


def _score_of(option: FitOptionFact) -> str:
    return f"{option.passed:,} of {option.cases:,} cases"


def _today_passes(facts: FitFacts, limits: FitLimits) -> bool:
    return any(
        _state(one, facts, limits) is FitOptionState.PASSES
        for one in _options(facts, FitOptionKind.CURRENT_PROMPT)
    )


def _without_result(option: FitOptionFact, state: FitOptionState, facts: FitFacts) -> Checked:
    if state is FitOptionState.SWITCHED_OFF:
        return _fine(f"It was left out of the test. The reason: {option.why}")
    if state is FitOptionState.TOO_FEW_CASES:
        return _unknown(
            f"{option.label} has {_score_of(option)}. That is too few to say whether it passes.",
            NextStep(text="Add more cases to the test set, then test again.", action="open_tests"),
        )
    if facts.test is not None and facts.test.newer_version is not None:
        return _unknown("The test set has changed since the test.", _TEST)
    if facts.test is not None and facts.test.running:
        return _unknown("The test of the cheaper options is still running.", _WAIT)
    why = option.why or "There is no result yet."
    return _unknown(f"{option.label} has no result. {why}", _TEST)


_NOT_TESTED = _unknown("The cheaper options have not been tested yet.", _TEST)


def _better_prompt_fails(facts: FitFacts, limits: FitLimits) -> Checked:
    option = next(iter(_options(facts, FitOptionKind.IMPROVED_PROMPT)), None)
    if option is None:
        return _NOT_TESTED
    if _today_passes(facts, limits):
        return _fine("The current prompt passes as well, so the prompt is not the problem.")
    state = _state(option, facts, limits)
    if state is FitOptionState.PASSES:
        current = next(iter(_options(facts, FitOptionKind.CURRENT_PROMPT)), None)
        beside = (
            f" The current prompt has {_score_of(current)}." if current and current.cases else ""
        )
        name = option.prompt or "the better prompt"
        return _no(
            Verdict.IMPROVE_PROMPT,
            f"“{name}” passes with {_score_of(option)}.{beside}",
            NextStep(
                text=f"Use “{name}” for this task, and keep the test set.", action="open_prompts"
            ),
            value=_score_of(option),
        )
    if state is FitOptionState.FAILS:
        return _fine(f"The better prompt has {_score_of(option)}. {option.why}", _score_of(option))
    if state is FitOptionState.SKIPPED:
        return _unknown(
            "No better prompt was tested.",
            NextStep(
                text="Write a better prompt or let the app improve the current one, then test it.",
                action="open_prompts",
            ),
        )
    return _without_result(option, state, facts)


_CONNECT = "Tune later only for tone or format."


def _facts_are_stable(facts: FitFacts, limits: FitLimits) -> Checked:
    match facts.answers.facts:
        case FitFactChange.FAST:
            return _no(
                Verdict.USE_RETRIEVAL,
                "The facts change every month or more often. A tuned model would go on giving the "
                "old ones.",
                NextStep(
                    text=f"Connect the source of these facts, so that the model reads them with "
                    f"each question. {_CONNECT}",
                    action="open_sources",
                ),
                value="every month or more often",
            )
        case FitFactChange.UNKNOWN:
            return _unknown(
                "Nobody has said how often the facts change.",
                _ask("Find out how often the facts change that the answers rest on."),
            )
        case FitFactChange.SLOW:
            return _fine("The facts change a few times a year.", "a few times a year")
    return _fine("The facts stay the same.", "stable")


def _no_source_needed(facts: FitFacts, limits: FitLimits) -> Checked:
    match facts.answers.citation:
        case FitYesNo.YES:
            return _no(
                Verdict.USE_RETRIEVAL,
                "Each answer has to name its source. A tuned model cannot say where it read "
                "something.",
                NextStep(
                    text=f"Connect the documents that the answers have to cite. {_CONNECT}",
                    action="open_sources",
                ),
                value="yes",
            )
        case FitYesNo.UNKNOWN:
            return _unknown(
                "Nobody has said whether an answer needs a source.",
                _ask("Find out whether each answer has to name its source."),
            )
    return _fine("No answer has to name its source.", "no")


def _same_for_everybody(facts: FitFacts, limits: FitLimits) -> Checked:
    match facts.answers.per_person:
        case FitYesNo.YES:
            return _no(
                Verdict.USE_RETRIEVAL,
                "The right answer depends on who is asking. A tuned model gives everybody the same "
                "answer, also what a person may not see.",
                NextStep(
                    text="Connect the source with the rights of each person, so that the model "
                    f"reads only what this person may see. {_CONNECT}",
                    action="open_sources",
                ),
                value="yes",
            )
        case FitYesNo.UNKNOWN:
            return _unknown(
                "Nobody has said whether the answer depends on the person who asks.",
                _ask("Find out whether the right answer depends on who is asking."),
            )
    return _fine("Everybody gets the same answer.", "no")


def _retrieval_fails(facts: FitFacts, limits: FitLimits) -> Checked:
    option = next(iter(_options(facts, FitOptionKind.RETRIEVAL)), None)
    if option is None:
        return _NOT_TESTED
    if _today_passes(facts, limits):
        return _fine("The current prompt passes without documents.")
    state = _state(option, facts, limits)
    if state is FitOptionState.PASSES:
        return _no(
            Verdict.USE_RETRIEVAL,
            f"With your documents, the model passes with {_score_of(option)}.",
            NextStep(
                text=f"Give the model your documents with each question. {_CONNECT}",
                action="open_sources",
            ),
            value=_score_of(option),
        )
    if state is FitOptionState.FAILS:
        return _fine(
            f"With your documents, the model has {_score_of(option)}. {option.why}",
            _score_of(option),
        )
    if state is FitOptionState.SKIPPED:
        return _fine(f"It could not be tested. {option.why}")
    return _without_result(option, state, facts)


def _smaller_model_fails(facts: FitFacts, limits: FitLimits) -> Checked:
    options = _options(facts, FitOptionKind.SMALL_MODEL)
    if not options:
        return _NOT_TESTED
    states = [(one, _state(one, facts, limits)) for one in options]
    passing = [one for one, state in states if state is FitOptionState.PASSES]
    cheaper = [one for one in passing if not _costs_more(one, facts)]
    if cheaper:
        best = min(cheaper, key=_price_order)
        return _no(
            Verdict.USE_SMALLER_MODEL,
            f"{best.label} passes with {_score_of(best)}, without any tuning."
            f"{_tuned_beside(best, facts)}",
            NextStep(text=f"Send this task to {best.label}.", action="open_router"),
            value=_score_of(best),
        )
    if passing:
        names = ", ".join(one.label for one in passing)
        return _fine(f"{names} passes, but costs more than the model that is in use.")
    failing = [one for one, state in states if state is FitOptionState.FAILS]
    if failing:
        best = max(failing, key=lambda one: (one.passed / one.cases if one.cases else 0, one.key))
        return _fine(
            f"The best smaller model is {best.label}, with {_score_of(best)}. {best.why}",
            _score_of(best),
        )
    option, state = states[0]
    if state is FitOptionState.SKIPPED:
        return _unknown(
            f"No smaller stock model was tested. {option.why}",
            NextStep(text="Test at least one smaller stock model.", action="open_options"),
        )
    return _without_result(option, state, facts)


def _costs_more(option: FitOptionFact, facts: FitFacts) -> bool:
    """Only when both costs are known, in the same currency."""
    today = next(iter(_options(facts, FitOptionKind.CURRENT_PROMPT)), None)
    ours, theirs = option.cost_per_1000, today.cost_per_1000 if today else None
    if ours is None or theirs is None or ours.currency != theirs.currency:
        return False
    return int(ours.amount_micros) >= int(theirs.amount_micros)


def _price_order(option: FitOptionFact) -> tuple[bool, int, str]:
    cost = option.cost_per_1000
    return cost is None, int(cost.amount_micros) if cost else 0, option.key


def _tuned_beside(option: FitOptionFact, facts: FitFacts) -> str:
    tuned = facts.tuned
    if tuned is None or not tuned.cases or not option.cases:
        return ""
    points = 100 * (tuned.passed / tuned.cases - option.passed / option.cases)
    if points <= 0:
        return f" The tuned version {tuned.label} is no better."
    return (
        f" The tuned version {tuned.label} would be better by {points:.1f} points, with "
        f"{tuned.passed:,} of {tuned.cases:,} cases, but nobody needs that to pass."
    )


# --- cost


def _saving_is_positive(facts: FitFacts, limits: FitLimits) -> Checked:
    estimate = facts.estimate
    if estimate is None:
        return _unknown(
            "Nobody has worked out yet what tuning costs and saves.",
            NextStep(text="Work out cost and payback.", action="open_estimate"),
        )
    text = f"{estimate.headline} {estimate.detail}".strip()
    step = NextStep(text=estimate.next_step, action="open_estimate")
    if estimate.outcome is FitOutcome.UNKNOWN:
        return _unknown(text, step)
    volume = None if estimate.volume is None else f"{words.tokens(estimate.volume)} tokens a month"
    if estimate.outcome is not FitOutcome.PAYS:
        # the headline of the answer already says that it does not pay back
        text = estimate.detail or estimate.headline
        return _no(Verdict.NO_PAYBACK, text, step, volume, estimate.break_even_text)
    return _loses_to_the_cheapest(facts) or _fine(text, volume, estimate.break_even_text)


def _loses_to_the_cheapest(facts: FitFacts) -> Checked | None:
    """A saving against the dearest model says nothing when a cheaper one passes too (FIT-11)."""
    rival, estimate = facts.rival, facts.estimate
    if rival is None or estimate is None or estimate.volume is None:
        return None
    if rival.break_even is not None and estimate.volume >= rival.break_even:
        return None
    volume = f"{words.tokens(estimate.volume)} tokens a month"
    needed = (
        "never" if rival.break_even is None else f"{words.tokens(rival.break_even)} tokens a month"
    )
    against = (
        "Against it, own GPUs never pay back."
        if rival.break_even is None
        else f"Against it, own GPUs cost no more from {needed}, and this task has {volume}."
    )
    return _no(
        Verdict.NO_PAYBACK,
        f"{rival.label} passes too, and costs {rival.price} for 1M tokens. {against}",
        NextStep(
            text=f"Send this task to {rival.label}. Check again when the volume or a price "
            "changes.",
            action="open_router",
        ),
        volume,
        needed,
    )


# --- what has to be there first


def _has_owner(facts: FitFacts, limits: FitLimits) -> Checked:
    if facts.owner.strip():
        return _fine(f"{facts.owner.strip()} owns this model line.", facts.owner.strip())
    return _no(
        Verdict.NOT_YET,
        "Nobody owns this model line.",
        NextStep(text="Name a person who answers for the results.", action="open_line"),
    )


def _rules_are_settled(facts: FitFacts, limits: FitLimits) -> Checked:
    match facts.answers.rules:
        case FitRulesState.CHANGING:
            return _no(
                Verdict.NOT_YET,
                "The rules for a right answer still change. A tuned model would learn rules that "
                "soon no longer count.",
                _ask("Wait until the rules for a right answer are settled."),
                value="still changing",
            )
        case FitRulesState.UNKNOWN:
            return _unknown(
                "Nobody has said whether the rules for a right answer are settled.",
                _ask("Agree on what a right answer is, and write the rules down."),
            )
    return _fine("People agree on what a right answer is.", "settled")


def _one_kind_of_task(facts: FitFacts, limits: FitLimits) -> Checked:
    match facts.answers.narrowness:
        case FitNarrowness.MANY:
            return _no(
                Verdict.NOT_YET,
                "This is many different kinds of work. One small model learns one kind well.",
                _ask("Split the work into single tasks, and check each one by itself."),
                value="many kinds of work",
            )
        case FitNarrowness.UNKNOWN:
            return _unknown(
                "Nobody has said how many kinds of work this is.",
                _ask("Say whether this is one kind of work or several."),
            )
        case FitNarrowness.FEW:
            return _fine("It is a few similar kinds of work.", "a few kinds of work")
    return _fine("It is one kind of work.", "one kind of work")


def _form_is_known(facts: FitFacts, limits: FitLimits) -> Checked:
    match facts.answers.form:
        case FitAnswerForm.UNKNOWN:
            return _unknown(
                "Nobody has said what an answer looks like.",
                _ask("Look at some right answers and say whether they have the same form."),
            )
        case FitAnswerForm.FREE:
            return _fine("The answers are free text.", "free text")
        case FitAnswerForm.SIMILAR:
            return _fine("The answers have the same parts in the same order.", "the same parts")
    return _fine("The answers always have the same form.", "a fixed form")


def _enough_test_cases(facts: FitFacts, limits: FitLimits) -> Checked:
    limit = f"at least {limits.test_cases:,} cases"
    found = facts.test_set
    if found is None:
        return _no(
            Verdict.NOT_YET,
            "There is no agreed test set.",
            NextStep(
                text="Create a test set with questions and right answers.", action="open_tests"
            ),
            value="none",
            limit=limit,
        )
    name = f"“{found.name}”, version {found.version},"
    if found.cases < limits.test_cases:
        lacking = limits.test_cases - found.cases
        return _no(
            Verdict.NOT_YET,
            f"{name} has {found.cases:,} cases. That is too few to prove anything.",
            NextStep(
                text=f"Add at least {_more(lacking, 'case')} to the test set.", action="open_tests"
            ),
            value=f"{found.cases:,} cases",
            limit=limit,
        )
    return _fine(f"{name} has {found.cases:,} cases.", f"{found.cases:,} cases", limit)


def _options_are_tested(facts: FitFacts, limits: FitLimits) -> Checked:
    test = facts.test
    if test is None:
        return _no(
            Verdict.NOT_YET, "The cheaper options have not been tested yet.", _TEST, value="none"
        )
    if test.newer_version is not None:
        return _no(
            Verdict.NOT_YET,
            f"The options were tested on version {test.test_set_version} of "
            f"“{test.test_set_name}”, and version {test.newer_version} is in use now.",
            _TEST,
            value=f"version {test.test_set_version}",
            limit=f"version {test.newer_version}",
        )
    if test.running:
        return _unknown("The test of the cheaper options is still running.", _WAIT)
    return _fine(f"They were tested on version {test.test_set_version} of “{test.test_set_name}”.")


def _some_model_passes(facts: FitFacts, limits: FitLimits) -> Checked:
    if facts.test is None:
        return _NOT_TESTED
    states = [(one, _state(one, facts, limits)) for one in facts.test.options]
    passing = [one for one, state in states if state is FitOptionState.PASSES]
    if passing:
        best = max(passing, key=lambda one: (one.passed / one.cases, one.key))
        return _fine(f"{best.label} passes with {_score_of(best)}.", _score_of(best))
    today = [(one, state) for one, state in states if one.kind is not FitOptionKind.SMALL_MODEL]
    failing = [one for one, state in today if state is FitOptionState.FAILS]
    if failing:
        best = max(failing, key=lambda one: (one.passed / one.cases, one.key))
        return _no(
            Verdict.NOT_YET,
            f"No model passes, not even the largest one that was tested. The best is {best.label}, "
            f"with {_score_of(best)}. The task or the test may be the problem.",
            NextStep(
                text="Read the failed cases. Correct the test set, make the task simpler, or test "
                "a larger model.",
                action="open_options",
            ),
            value=_score_of(best),
        )
    option, state = today[0] if today else states[0]
    if state in (FitOptionState.SWITCHED_OFF, FitOptionState.SKIPPED):
        return _unknown("The model that does this work today was not tested.", _TEST)
    return _without_result(option, state, facts)


def _more(count: int, what: str) -> str:
    return f"{count:,} more {what}{'' if count == 1 else 's'}"


def _enough_examples(facts: FitFacts, limits: FitLimits) -> Checked:
    limit = f"at least {limits.usable_examples:,}"
    examples = facts.examples
    usable = examples.usable if examples else 0
    found = (
        f"“{examples.name}” has {usable:,} usable examples."
        if examples
        else "There is no dataset with examples yet."
    )
    if usable >= limits.usable_examples:
        return _fine(found, f"{usable:,}", limit)
    teacher = facts.teacher
    if teacher is not None and teacher.allowed:
        return _no(
            Verdict.DISTIL,
            f"{found} But {teacher.label} passes the test, and its licence lets it write examples "
            "for a small model.",
            NextStep(text="Start a distillation run.", action="open_distill"),
            f"{usable:,}",
            limit,
        )
    lacking = limits.usable_examples - usable
    beside = f" {teacher.label} may not write them: {teacher.reason}" if teacher else ""
    return _no(
        Verdict.NOT_YET,
        f"{found}{beside}",
        NextStep(
            text=f"Add at least {_more(lacking, 'example')} with a checked answer.",
            action="open_datasets",
        ),
        f"{usable:,}",
        limit,
    )


#: Every rule, in the order in which it is shown and checked.
RULES: tuple[Rule, ...] = (
    Rule("better_prompt_fails", "No better prompt passes the test", _better_prompt_fails),
    Rule("facts_are_stable", "The facts behind the answers do not change fast", _facts_are_stable),
    Rule("no_source_needed", "No answer has to name its source", _no_source_needed),
    Rule("same_for_everybody", "The answer does not depend on who is asking", _same_for_everybody),
    Rule("retrieval_fails", "The model does not pass with your documents", _retrieval_fails),
    Rule("smaller_model_fails", "No smaller stock model passes the test", _smaller_model_fails),
    Rule("saving_is_positive", "It saves more than it costs", _saving_is_positive),
    Rule("has_owner", "Somebody owns the model line", _has_owner),
    Rule("rules_are_settled", "The rules for a right answer are settled", _rules_are_settled),
    Rule("one_kind_of_task", "It is one kind of work", _one_kind_of_task),
    Rule("form_is_known", "It is known what an answer looks like", _form_is_known),
    Rule("enough_test_cases", "The test set is large enough", _enough_test_cases),
    Rule("options_are_tested", "The cheaper options were tested", _options_are_tested),
    Rule("some_model_passes", "At least one model can do the task", _some_model_passes),
    Rule("enough_examples", "There are enough usable examples", _enough_examples),
)


def _tuning_fits(facts: FitFacts) -> RuleFinding:
    saving = facts.estimate.headline if facts.estimate else ""
    return RuleFinding(
        rule="tuning_fits",
        title="The task fits, and nothing cheaper passes",
        outcome=Outcome.PASSED,
        detail=f"All {len(RULES)} rules speak for tuning. {saving}".strip(),
    )


# --- words around the answer


def _headline(verdict: Verdict, facts: FitFacts, missing: tuple[str, ...]) -> str:
    match verdict:
        case Verdict.IMPROVE_PROMPT:
            return "Do not fine-tune. A better prompt already does this task."
        case Verdict.USE_RETRIEVAL:
            return "Do not fine-tune. Give the model your documents with each question instead."
        case Verdict.USE_SMALLER_MODEL:
            return "Do not fine-tune. A smaller stock model already does this task."
        case Verdict.NO_PAYBACK:
            uncertain = facts.estimate and facts.estimate.outcome is FitOutcome.UNCERTAIN
            return (
                "Do not fine-tune. It is not certain that it would pay back."
                if uncertain
                else "Do not fine-tune. It would not pay back."
            )
        case Verdict.NOT_YET:
            count = "One thing is" if len(missing) == 1 else f"{len(missing)} things are"
            return f"Do not fine-tune yet. {count} missing."
        case Verdict.DISTIL:
            return "Distil. A larger model does this task and can teach a small one."
    return "Fine-tune. The task fits, nothing cheaper passes, and it pays back."


def _warnings(facts: FitFacts) -> Iterable[str]:
    """What stays worth knowing, whatever the answer is (FIT-2)."""
    answers = facts.answers
    if answers.facts is FitFactChange.FAST:
        yield "The facts change fast. Use retrieval for them, because tuning would freeze them."
    if answers.facts is FitFactChange.SLOW:
        yield (
            "The facts change a few times a year. Keep them in documents that the model reads, "
            "or plan a new training run after each change."
        )
    if (new := facts.new_facts) is not None:
        most = "Most rows" if new.sure else "Probably most rows"
        yield (
            f"{most} of {new.dataset_name} teach facts that {new.model_name} does not know: "
            f"{new.percent:g}% of the rows that were asked. Keep these facts in documents, and test "
            "retrieval before you train on them."
        )
    if answers.per_person is FitYesNo.YES:
        yield (
            "The answer depends on who is asking. Use retrieval with the rights of each person. A "
            "tuned model could tell one person what only another one may see."
        )
    if answers.citation is FitYesNo.YES:
        yield "Answers have to name a source. Use retrieval, because a tuned model has no sources."
    if answers.narrowness is FitNarrowness.FEW:
        yield "This is more than one kind of work. Check the result for each kind by itself."
    if answers.form is FitAnswerForm.FREE:
        yield (
            "The answers are free text. Tuning helps most with a fixed form, and free text is "
            "harder to test."
        )
    estimate, test = facts.estimate, facts.test
    if estimate is not None and estimate.changed_since:
        yield f"The estimate is out of date. {' '.join(estimate.changed_since)}"
    if estimate is not None and estimate.replaces is not None and test is not None:
        today = next(iter(_options(facts, FitOptionKind.CURRENT_PROMPT)), None)
        if today is not None and today.model_id not in (None, estimate.replaces):
            yield (
                f"The estimate compares the cost with {estimate.replaces}, and the test used "
                f"{today.model_id}. Use the same model in both."
            )


def _scores(facts: FitFacts) -> Iterable[FitScore]:
    answers, estimate = facts.answers, facts.estimate
    points: int | None = None
    detail = "It is not known how many tokens the task needs, or from which volume it pays."
    if estimate is not None and estimate.volume is not None and estimate.break_even:
        times = estimate.volume / estimate.break_even
        points = 2 if times >= 1.25 else 1 if times >= 1 else 0
        detail = (
            f"{words.tokens(estimate.volume)} tokens a month. Own GPUs cost no more from "
            f"{words.tokens(estimate.break_even)} a month."
        )
    yield FitScore(name="Volume", points=points, detail=detail)
    yield FitScore(
        name="Narrowness",
        points=_points(answers.narrowness, FitNarrowness.ONE, FitNarrowness.FEW),
        detail=_one_kind_of_task(facts, FitLimits()).detail,
    )
    yield FitScore(
        name="Stability of facts",
        points=_points(answers.facts, FitFactChange.STABLE, FitFactChange.SLOW),
        detail=_facts_are_stable(facts, FitLimits()).detail,
    )
    yield FitScore(
        name="Form of the answers",
        points=_points(answers.form, FitAnswerForm.FIXED, FitAnswerForm.SIMILAR),
        detail=_form_is_known(facts, FitLimits()).detail,
    )


def _points(answer: str, best: str, middle: str) -> int | None:
    if answer == "unknown":
        return None
    return 2 if answer == best else 1 if answer == middle else 0

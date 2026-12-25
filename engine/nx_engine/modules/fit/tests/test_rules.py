"""The decision table of the verdict: every rule, and every pair of rules (#63).

All facts here are made up.
"""

from __future__ import annotations

from collections.abc import Callable
from itertools import combinations
from typing import Any

import pytest

from nx_engine.contracts.fit import Outcome, RuleFinding, Verdict
from nx_engine.core.types import Money
from nx_engine.modules.fit.estimate.payback import FitOutcome
from nx_engine.modules.fit.options.compare import FitOptionKind
from nx_engine.modules.fit.verdict.facts import (
    FitAnswerForm,
    FitEstimateFact,
    FitExamplesFact,
    FitFactChange,
    FitFacts,
    FitLimits,
    FitNarrowness,
    FitOptionFact,
    FitOptionState,
    FitRivalFact,
    FitRulesState,
    FitTaskAnswers,
    FitTeacherFact,
    FitTestFact,
    FitTestSetFact,
    FitTunedFact,
    FitYesNo,
)
from nx_engine.modules.fit.verdict.rules import ORDER, RULES, Decision, decide

ID = "01900000-0000-7000-8000-000000000001"
LIMITS = FitLimits()
CURRENT, IMPROVED = FitOptionKind.CURRENT_PROMPT, FitOptionKind.IMPROVED_PROMPT
SMALL, RETRIEVAL = FitOptionKind.SMALL_MODEL, FitOptionKind.RETRIEVAL
PASSES, FAILS = FitOptionState.PASSES, FitOptionState.FAILS


def option(kind: FitOptionKind, passed: int, **more: Any) -> FitOptionFact:
    """200 cases, and 180 are needed."""
    values: dict[str, Any] = {
        "key": kind.value,
        "kind": kind,
        "label": f"Sample {kind.value.replace('_', ' ')}",
        "model_id": "sample-small" if kind is SMALL else "sample-large",
        "prompt": "Prompt 2" if kind is IMPROVED else "Prompt 1",
        "state": PASSES if passed >= 180 else FAILS,
        "passed": passed,
        "cases": 200,
    }
    return FitOptionFact(**(values | more))


def good() -> FitFacts:
    """A task for which every rule speaks for tuning."""
    return FitFacts(
        owner="Sample Owner",
        answers=FitTaskAnswers(
            narrowness=FitNarrowness.ONE,
            facts=FitFactChange.STABLE,
            form=FitAnswerForm.FIXED,
            citation=FitYesNo.NO,
            per_person=FitYesNo.NO,
            rules=FitRulesState.SETTLED,
        ),
        examples=FitExamplesFact(dataset_version_id=ID, name="Sample pairs", usable=100, rows=120),
        test_set=FitTestSetFact(name="Sample cases", version=2, cases=200),
        test=FitTestFact(
            id=ID,
            test_set_name="Sample cases",
            test_set_version=2,
            running=False,
            newer_version=None,
            options=[
                option(CURRENT, 184),
                option(IMPROVED, 178),
                option(SMALL, 120),
                option(RETRIEVAL, 176),
            ],
        ),
        estimate=FitEstimateFact(
            id=ID,
            outcome=FitOutcome.PAYS,
            headline="Tuning pays back in about 3 months.",
            detail="",
            next_step="Start a run.",
            replaces="sample-large",
            volume=2_000_000_000,
            break_even=900_000_000,
            break_even_text="900 million tokens a month, with 2 GPUs",
            changed_since=[],
        ),
        teacher=FitTeacherFact(
            model_id="sample-large", label="Sample Large", allowed=False, reason="Its terms say no."
        ),
    )


def inside(facts: FitFacts, part: str, /, **changes: Any) -> FitFacts:
    """The same facts with other values in one part. Facts themselves never change."""
    return facts.model_copy(update={part: getattr(facts, part).model_copy(update=changes)})


def but(facts: FitFacts, /, **parts: Any) -> FitFacts:
    return facts.model_copy(update=parts)


def with_option(facts: FitFacts, kind: FitOptionKind, passed: int, **more: Any) -> FitFacts:
    assert facts.test is not None
    options = [
        option(kind, passed, **more) if one.kind is kind else one for one in facts.test.options
    ]
    return inside(facts, "test", options=options)


# --- one change for each way in which a rule can speak against tuning

Change = Callable[[FitFacts], FitFacts]


def answer(**changes: Any) -> Change:
    return lambda facts: inside(facts, "answers", **changes)


def estimate(outcome: FitOutcome) -> Change:
    words = {"headline": "Made up.", "next_step": "Look again."}
    return lambda facts: inside(facts, "estimate", outcome=outcome, **words)


def cheaper_rival(break_even: int | None) -> Change:
    """Another model passes too, and own GPUs lose against its price."""
    rival = FitRivalFact(
        model_id="made-up", label="Sample Cheap", break_even=break_even, price="0.18 USD"
    )
    return lambda facts: but(facts, rival=rival)


def no_estimate(facts: FitFacts) -> FitFacts:
    return but(facts, estimate=None)


def current_fails(facts: FitFacts) -> FitFacts:
    """The model in use does not pass today, so a better prompt or documents could help."""
    return with_option(facts, CURRENT, 100)


def better_prompt(facts: FitFacts) -> FitFacts:
    return with_option(current_fails(facts), IMPROVED, 190)


def with_documents(facts: FitFacts) -> FitFacts:
    return with_option(current_fails(facts), RETRIEVAL, 192)


def small_passes(facts: FitFacts) -> FitFacts:
    return with_option(facts, SMALL, 181)


def no_owner(facts: FitFacts) -> FitFacts:
    return but(facts, owner=" ")


def small_test_set(facts: FitFacts) -> FitFacts:
    assert facts.test is not None
    options = [
        one.model_copy(update={"cases": 12, "passed": 12 if one.state is PASSES else 5})
        for one in facts.test.options
    ]
    return inside(inside(facts, "test", options=options), "test_set", cases=12)


def old_test(facts: FitFacts) -> FitFacts:
    return inside(facts, "test", newer_version=3)


def nothing_passes(facts: FitFacts) -> FitFacts:
    return current_fails(facts)


def few_examples(facts: FitFacts) -> FitFacts:
    return inside(facts, "examples", usable=99)


def few_examples_and_a_teacher(facts: FitFacts) -> FitFacts:
    return inside(few_examples(facts), "teacher", allowed=True)


#: The table. The rule that decides, the change of the facts, and the verdict.
TABLE: list[tuple[str, str, Change, Verdict]] = [
    ("better_prompt_fails", "it passes", better_prompt, Verdict.IMPROVE_PROMPT),
    ("facts_are_stable", "fast", answer(facts=FitFactChange.FAST), Verdict.USE_RETRIEVAL),
    ("no_source_needed", "yes", answer(citation=FitYesNo.YES), Verdict.USE_RETRIEVAL),
    ("same_for_everybody", "depends", answer(per_person=FitYesNo.YES), Verdict.USE_RETRIEVAL),
    ("retrieval_fails", "it passes", with_documents, Verdict.USE_RETRIEVAL),
    ("smaller_model_fails", "it passes", small_passes, Verdict.USE_SMALLER_MODEL),
    ("saving_is_positive", "no", estimate(FitOutcome.DOES_NOT_PAY), Verdict.NO_PAYBACK),
    ("saving_is_positive", "a cheaper model", cheaper_rival(10**15), Verdict.NO_PAYBACK),
    ("saving_is_positive", "never", cheaper_rival(None), Verdict.NO_PAYBACK),
    ("saving_is_positive", "unsure", estimate(FitOutcome.UNCERTAIN), Verdict.NO_PAYBACK),
    ("facts_are_stable", "unknown", answer(facts=FitFactChange.UNKNOWN), Verdict.NOT_YET),
    ("no_source_needed", "unknown", answer(citation=FitYesNo.UNKNOWN), Verdict.NOT_YET),
    ("same_for_everybody", "unknown", answer(per_person=FitYesNo.UNKNOWN), Verdict.NOT_YET),
    ("saving_is_positive", "unknown", estimate(FitOutcome.UNKNOWN), Verdict.NOT_YET),
    ("saving_is_positive", "no estimate", no_estimate, Verdict.NOT_YET),
    ("has_owner", "nobody", no_owner, Verdict.NOT_YET),
    ("rules_are_settled", "changing", answer(rules=FitRulesState.CHANGING), Verdict.NOT_YET),
    ("rules_are_settled", "unknown", answer(rules=FitRulesState.UNKNOWN), Verdict.NOT_YET),
    ("one_kind_of_task", "many", answer(narrowness=FitNarrowness.MANY), Verdict.NOT_YET),
    ("one_kind_of_task", "unknown", answer(narrowness=FitNarrowness.UNKNOWN), Verdict.NOT_YET),
    ("form_is_known", "unknown", answer(form=FitAnswerForm.UNKNOWN), Verdict.NOT_YET),
    ("some_model_passes", "none", nothing_passes, Verdict.NOT_YET),
    ("enough_examples", "99", few_examples, Verdict.NOT_YET),
    ("enough_examples", "99, teacher", few_examples_and_a_teacher, Verdict.DISTIL),
]
NAMES = [f"{rule}: {what}" for rule, what, _, _ in TABLE]


def after(*changes: Change) -> Decision:
    facts = good()
    for change in changes:
        facts = change(facts)
    return decide(facts, LIMITS)


def test_everything_speaks_for_tuning() -> None:
    found = after()
    assert found.verdict is Verdict.FINE_TUNE
    assert found.decided_by.rule == "tuning_fits"
    assert [one.outcome for one in found.findings] == [Outcome.PASSED] * (len(RULES) + 1)
    assert (found.missing, found.warnings) == ((), ())
    assert [score.points for score in found.scores] == [2, 2, 2, 2]


@pytest.mark.parametrize(("rule", "what", "change", "verdict"), TABLE, ids=NAMES)
def test_each_rule_alone(rule: str, what: str, change: Change, verdict: Verdict) -> None:
    found = after(change)
    assert (found.verdict, found.decided_by.rule) == (verdict, rule), what
    assert found.decided_by.detail
    assert found.next_step.text
    assert found.headline.startswith(("Do not fine-tune", "Distil"))
    if verdict is Verdict.NOT_YET:
        assert found.missing


def test_the_table_covers_every_rule_and_every_verdict() -> None:
    # these two rules also need a change of the whole test, and have their own tests below
    own_tests = {"enough_test_cases", "options_are_tested"}
    assert {rule for rule, _, _, _ in TABLE} | own_tests == {rule.name for rule in RULES}
    assert {verdict for _, _, _, verdict in TABLE} | {Verdict.FINE_TUNE} == set(Verdict)


def place(finding: RuleFinding) -> tuple[int, bool, int]:
    """The documented order: the verdict, then what is wrong before what is unknown, then the rule."""
    assert finding.points_to is not None
    rules = [rule.name for rule in RULES]
    unknown = finding.outcome is Outcome.UNKNOWN
    return ORDER.index(finding.points_to), unknown, rules.index(finding.rule)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        pytest.param(one, other, id=f"{NAMES[one]} | {NAMES[other]}")
        for one, other in combinations(range(len(TABLE)), 2)
        if TABLE[one][0] != TABLE[other][0]
    ],
)
def test_each_pair_of_rules(one: int, other: int) -> None:
    """The documented order decides, and both findings are shown."""
    first, second = TABLE[one], TABLE[other]
    facts = good()
    if "passes" in first[1] + second[1]:
        facts = current_fails(facts)
    for _, _, change, _ in (first, second):
        facts = change(facts)
    found = decide(facts, LIMITS)
    shown = {finding.rule: finding for finding in found.findings}
    pointing = []
    for rule, _, _, verdict in (first, second):
        # "no model passes" cannot be true together with a model that passes
        if rule == "some_model_passes" and shown[rule].outcome is Outcome.PASSED:
            continue
        # a teacher has to pass the test itself
        if verdict is Verdict.DISTIL and facts.teacher is None:
            continue
        assert shown[rule].points_to is verdict
        assert shown[rule].outcome is not Outcome.PASSED
        pointing.append((place(shown[rule]), verdict))
    expected, verdict = min(pointing)
    assert found.verdict is verdict
    # a change can speak against a third rule too, and that one may come first
    assert place(found.decided_by) <= expected
    assert place(found.decided_by) == min(
        place(finding) for finding in found.findings if finding.points_to is not None
    )


def test_the_same_facts_always_give_the_same_answer() -> None:
    facts = no_owner(small_passes(good()))
    first = decide(facts, LIMITS)
    copy = FitFacts.model_validate_json(facts.model_dump_json())
    assert copy.test is not None
    copy = inside(copy, "test", options=copy.test.options[::-1])
    assert decide(copy, LIMITS) == first == decide(facts, LIMITS)
    # each rule is named, and says what it found
    assert [one.rule for one in first.findings] == [rule.name for rule in RULES]
    assert all(one.title and one.detail for one in first.findings)


# --- the limits


@pytest.mark.parametrize(("usable", "verdict"), [(99, "not_yet"), (100, "fine_tune")])
def test_fewer_than_100_examples_is_not_yet(usable: int, verdict: str) -> None:
    found = decide(inside(good(), "examples", usable=usable), LIMITS)
    assert found.verdict == verdict
    if usable == 99:
        assert found.missing == ("Add at least 1 more example with a checked answer.",)
        assert (found.decided_by.value, found.decided_by.limit) == ("99", "at least 100")


def test_a_project_can_set_its_own_limits() -> None:
    assert decide(good(), FitLimits(usable_examples=101)).verdict is Verdict.NOT_YET
    assert decide(good(), FitLimits(test_cases=201)).verdict is Verdict.NOT_YET


def test_no_dataset_at_all_is_not_yet() -> None:
    found = decide(but(good(), examples=None), LIMITS)
    assert found.verdict is Verdict.NOT_YET
    assert found.decided_by.detail.startswith("There is no dataset with examples yet.")


# --- the corner cases


def test_a_test_set_that_is_too_small_supports_no_claim() -> None:
    """Also when every one of its 12 cases passes."""
    for change in (better_prompt, with_documents, small_passes):
        found = after(change, small_test_set)
        assert found.verdict is Verdict.NOT_YET
        assert "Add at least 18 more cases to the test set." in found.missing
        shown = {one.rule: one for one in found.findings}
        assert shown["enough_test_cases"].value == "12 cases"


def test_the_rules_of_the_test_can_also_say_too_few_cases() -> None:
    facts = with_option(good(), SMALL, 180, state=FitOptionState.TOO_FEW_CASES)
    found = decide(facts, LIMITS)
    assert (found.verdict, found.decided_by.rule) == (Verdict.NOT_YET, "smaller_model_fails")
    assert "too few to say whether it passes" in found.decided_by.detail


def test_a_stock_model_wins_although_tuning_would_be_a_little_better() -> None:
    tuned = FitTunedFact(label="“Sample v3”", passed=187, cases=200)
    found = decide(but(small_passes(good()), tuned=tuned), LIMITS)
    assert found.verdict is Verdict.USE_SMALLER_MODEL
    assert found.decided_by.detail == (
        "Sample small model passes with 181 of 200 cases, without any tuning. The tuned version "
        "“Sample v3” would be better by 3.0 points, with 187 of 200 cases, but nobody needs that "
        "to pass."
    )


def test_a_large_model_passes_a_small_one_does_not_and_there_are_no_answers() -> None:
    facts = but(good(), examples=None)
    found = decide(inside(facts, "teacher", allowed=True), LIMITS)
    assert found.verdict is Verdict.DISTIL
    assert found.next_step.action == "open_distill"
    found = decide(inside(facts, "teacher", allowed=False), LIMITS)
    assert found.verdict is Verdict.NOT_YET
    assert "Sample Large may not write them: Its terms say no." in found.decided_by.detail


def test_no_model_passes_not_even_the_largest() -> None:
    found = after(nothing_passes)
    assert found.verdict is Verdict.NOT_YET
    assert "not even the largest one" in found.decided_by.detail
    assert "The task or the test may be the problem." in found.decided_by.detail


def test_a_larger_model_is_no_smaller_model() -> None:
    """Somebody chose a model as "smaller" that costs more than the one in use."""
    dear, cheap = (Money(amount_micros=micros, currency="USD") for micros in (900, 100))
    facts = with_option(good(), CURRENT, 184, cost_per_1000=cheap)
    facts = with_option(facts, SMALL, 190, cost_per_1000=dear)
    found = decide(facts, LIMITS)
    assert found.verdict is Verdict.FINE_TUNE
    shown = {one.rule: one for one in found.findings}
    assert "costs more than the model that is in use" in shown["smaller_model_fails"].detail


def test_a_smaller_model_that_costs_the_same_is_enough() -> None:
    """Both run on this computer, where an answer costs nothing."""
    free = Money(amount_micros=0, currency="USD")
    facts = with_option(good(), CURRENT, 184, cost_per_1000=free)
    found = decide(with_option(facts, SMALL, 190, cost_per_1000=free), LIMITS)
    assert found.verdict is Verdict.USE_SMALLER_MODEL


def test_a_better_prompt_is_no_answer_when_the_current_one_passes() -> None:
    facts = with_option(with_option(good(), IMPROVED, 195), RETRIEVAL, 195)
    assert decide(facts, LIMITS).verdict is Verdict.FINE_TUNE


@pytest.mark.parametrize(
    ("kind", "rule"),
    [
        (IMPROVED, "better_prompt_fails"),
        (SMALL, "smaller_model_fails"),
        (RETRIEVAL, "retrieval_fails"),
    ],
)
def test_an_option_that_was_left_out_with_a_reason_does_not_stop_anything(
    kind: FitOptionKind, rule: str
) -> None:
    facts = good() if kind is SMALL else current_fails(good())
    off = FitOptionState.SWITCHED_OFF
    found = decide(with_option(facts, kind, 0, cases=0, state=off, why="Made up."), LIMITS)
    shown = {one.rule: one for one in found.findings}
    assert shown[rule].outcome is Outcome.PASSED
    assert "The reason: Made up." in shown[rule].detail


def test_a_smaller_model_has_to_be_tested() -> None:
    facts = with_option(
        good(), SMALL, 0, cases=0, state=FitOptionState.SKIPPED, why="None was chosen."
    )
    found = decide(facts, LIMITS)
    assert found.verdict is Verdict.NOT_YET
    assert found.missing == ("Test at least one smaller stock model.",)


def test_without_documents_there_is_nothing_to_test() -> None:
    skipped = {"cases": 0, "state": FitOptionState.SKIPPED, "why": "No documents."}
    facts = with_option(current_fails(good()), RETRIEVAL, 0, **skipped)
    shown = {one.rule: one for one in decide(facts, LIMITS).findings}
    assert shown["retrieval_fails"].outcome is Outcome.PASSED
    assert "No documents." in shown["retrieval_fails"].detail


def test_an_old_or_a_missing_test_is_no_evidence() -> None:
    for change in (better_prompt, with_documents, small_passes):
        found = after(change, old_test)
        assert found.verdict is Verdict.NOT_YET
        assert found.missing == ("Test the cheaper options on the test set of this model line.",)
    facts = but(good(), test=None)
    found = decide(facts, LIMITS)
    assert found.verdict is Verdict.NOT_YET
    assert found.missing == ("Test the cheaper options on the test set of this model line.",)
    missing = decide(but(facts, test_set=None), LIMITS).missing
    assert "Create a test set with questions and right answers." in missing


def test_a_test_that_still_runs_is_waited_for() -> None:
    facts = inside(good(), "test", running=True)
    facts = with_option(
        facts, SMALL, 0, cases=0, state=FitOptionState.NO_RESULT, why="It is not finished."
    )
    found = decide(facts, LIMITS)
    assert found.verdict is Verdict.NOT_YET
    assert "Wait for the test of the cheaper options." in found.missing


# --- warnings and scores (FIT-1, FIT-2)


def test_facts_that_change_and_rights_of_a_person_point_to_retrieval_in_every_case() -> None:
    """Also when another rule decides."""
    change = answer(facts=FitFactChange.FAST, per_person=FitYesNo.YES, citation=FitYesNo.YES)
    found = after(better_prompt, change)
    assert found.verdict is Verdict.IMPROVE_PROMPT
    assert len(found.warnings) == 3
    assert all("Use retrieval" in one for one in found.warnings)
    slow = after(answer(facts=FitFactChange.SLOW))
    assert slow.verdict is Verdict.FINE_TUNE
    assert "a few times a year" in slow.warnings[0]


def test_the_four_scores() -> None:
    change = answer(
        narrowness=FitNarrowness.FEW, facts=FitFactChange.FAST, form=FitAnswerForm.UNKNOWN
    )
    facts = inside(change(good()), "estimate", volume=1_000_000_000)
    found = decide(facts, LIMITS)
    assert [(one.name, one.points) for one in found.scores] == [
        ("Volume", 1),
        ("Narrowness", 1),
        ("Stability of facts", 0),
        ("Form of the answers", None),
    ]
    assert found.scores[0].detail == (
        "1 billion tokens a month. Own GPUs cost no more from 900 million a month."
    )
    assert decide(but(facts, estimate=None), LIMITS).scores[0].points is None


def test_two_models_in_one_comparison_are_pointed_out() -> None:
    facts = inside(good(), "estimate", replaces="another-model")
    assert "Use the same model in both." in decide(facts, LIMITS).warnings[0]

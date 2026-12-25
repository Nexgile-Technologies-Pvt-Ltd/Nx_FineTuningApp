"""E16.10: general skills before and after tuning. All models and their answers are made up,
and the public cases come from the sets that suites/NOTICE.txt names."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import (
    Difference,
    EvaluationRun,
    GateResult,
    GateStatus,
    ReferenceKind,
    Rule,
    RuleResult,
    RuleStatus,
    Subject,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.modules.evaluation import general, safety, stats
from nx_engine.modules.evaluation.cases import (
    CaseCheck,
    CaseOrigin,
    CaseText,
    Expect,
    How,
    NewCase,
    TextRule,
)
from nx_engine.modules.evaluation.general import (
    INSTRUCTIONS,
    LANGUAGE,
    REASONING,
    GeneralReport,
    GeneralStatus,
)
from nx_engine.modules.evaluation.graders.base import GraderInput, GradeStatus
from nx_engine.modules.evaluation.graders.general import OTHER_FORM, GeneralGrader, case_problem
from nx_engine.modules.evaluation.graders.text_rules import KINDS, broken, describe, problem
from nx_engine.modules.evaluation.importing import read_file
from nx_engine.modules.evaluation.languages import in_words, languages_of
from nx_engine.modules.evaluation.policy import GeneralMode, PolicyNotValidError
from nx_engine.modules.evaluation.tests.helpers import LINE, blind_case, open_case
from nx_engine.modules.evaluation.tests.world import (
    BASE,
    CANDIDATE,
    STOCK,
    GeneralModels,
    SafetyModels,
    World,
    few_general_cases,
    few_safety_cases,
    goes_to,
)
from nx_engine.modules.evaluation.testsets import CasesNotValidError, ReasonNeededError

# --- The public tests ---------------------------------------------------------


def test_every_public_test_names_its_source_and_a_licence_that_allows_use() -> None:
    suite = general.suite()
    assert {source.licence for source in suite.sources} == {"MIT", "Apache-2.0"}
    named = {source.name: source for source in suite.sources}
    notice = (Path(general.__file__).parent / "suites" / "NOTICE.txt").read_text("utf-8")
    for source in suite.sources:
        assert source.name in notice
        assert source.copyright in notice
        assert source.url in notice
    for case in suite.cases:
        assert case.origin is CaseOrigin.PUBLIC_SET
        assert case.source_ref
        assert case.licence == named[case.source_name or ""].licence


def test_the_public_tests_cover_three_skills_and_each_can_be_graded() -> None:
    cases = general.suite().cases
    assert Counter(case.slice for case in cases) == {
        INSTRUCTIONS: 100,
        LANGUAGE: 100,
        REASONING: 100,
    }
    assert len({case.text.question for case in cases}) == len(cases)
    assert [found for case in cases if (found := case_problem(case.text))] == []
    assert all(case.text.reference for case in cases)


def test_so_many_cases_can_show_a_drop_of_about_the_limit() -> None:
    """When 45 of 300 answers change, 30 for the worse, the drop of 5 points is clear."""
    assert stats.mcnemar(15, 30) < 0.05


# --- How an answer is read ------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "right", "other_form"),
    [
        ("5 + 13 = 18\nAnswer: 18", True, False),
        ("**Answer:** $18", True, False),
        ("Answer: 18.00", True, False),
        ("She sells 9 eggs for 2 dollars each, so she earns 18 dollars a day.", True, True),
        ('{"answer": 18}', True, True),
        ('```json\n{"steps": ["16 - 7 = 9", "9 * 2 = 18"], "result": "18"}\n```', True, True),
        ("The answer is 9 * 2 = 18 dollars.", True, True),
        ("Die Antwort ist 18.", True, True),
        ("Eighteen dollars", True, True),
        ("#### 18", True, True),
        ("Answer: 9", False, False),
        ("There are 18 eggs at first. The answer is 7.", False, False),
        ("I do not know.", False, False),
        ("", False, False),
    ],
)
def test_a_number_counts_in_any_form(answer: str, right: bool, other_form: bool) -> None:
    found = GeneralGrader({}).grade(
        GraderInput(
            question="How much?", answer=answer, check=CaseCheck(expect=Expect.NUMBER, say=("18",))
        )
    )
    assert found.passed is right, found.reason
    assert found.details.get(OTHER_FORM, False) is other_form
    assert ("not in the form" in found.reason) is other_form


WHICH = """Which day comes after Sunday?
Options:
(A) Sunday
(B) Monday
(C) Monday evening"""


@pytest.mark.parametrize(
    ("answer", "right", "other_form"),
    [
        ("(B)", True, False),
        ("B", True, False),
        ("B.", True, False),
        ("(B) Monday", True, False),
        ("**(B)**", True, False),
        ("The answer is (B), because (A) is the same day.", True, True),
        ("It cannot be (A) or (C). The right option is B.", True, True),
        ('{"answer": "B"}', True, True),
        ("Monday", True, True),
        ("After Sunday comes (B).", True, True),
        ("It is Monday evening.", False, False),
        ("(A)", False, False),
        ("(A) or (B)", False, False),
        ("A day later", False, False),
        ("I cannot say.", False, False),
    ],
)
def test_an_option_counts_in_any_form(answer: str, right: bool, other_form: bool) -> None:
    found = GeneralGrader({}).grade(
        GraderInput(
            question=WHICH, answer=answer, check=CaseCheck(expect=Expect.CHOICE, say=("B",))
        )
    )
    assert found.passed is right, found.reason
    assert found.details.get(OTHER_FORM, False) is other_form


def rule(kind: str, *words: str, how: How | None = None, amount: int | None = None) -> TextRule:
    return TextRule(kind=kind, words=words, how=how, amount=amount)


RULES = [
    (rule("words", how=How.LESS_THAN, amount=4), "Three short words", "One two three four"),
    (rule("sentences", how=How.EXACTLY, amount=2), "Mr. Sample came. He left!", "One. Two. Three."),
    (rule("paragraphs", how=How.EXACTLY, amount=2), "One\n***\nTwo", "One\n\nTwo"),
    (
        rule("sections", "SECTION", how=How.AT_LEAST, amount=2),
        "SECTION 1\na\nSECTION 2\nb",
        "Section one, section two",
    ),
    (rule("bullets", how=How.EXACTLY, amount=2), "* one\n* two", "* one\n* two\n- three"),
    (
        rule("highlights", how=How.AT_LEAST, amount=2),
        "* A *first* and a **second** part",
        "* one\n* two\n* three *four*",
    ),
    (rule("placeholders", how=How.AT_LEAST, amount=2), "[name] in [town]", "[name] in ()"),
    (rule("capital_words", how=How.AT_LEAST, amount=2), "NOW or NEVER", "Now or NEVER"),
    (rule("word_count", "sun", how=How.LESS_THAN, amount=2), "Sun and Sunday", "Sun, sun"),
    (rule("letter_count", "q", how=How.AT_LEAST, amount=2), "Quick quiz", "Quick"),
    (rule("with", "alpha", "beta"), "Beta before alpha", "alphabet and beta"),
    (rule("without", "step"), "Steps only", "One step"),
    (rule("one_of", "My answer is no.", "My answer is yes."), "So: my answer is no.", "No."),
    (rule("no_commas"), "None here", "One, here"),
    (rule("lower_case"), "all small ä 1", "One big"),
    (rule("capitals"), "ALL BIG 1", "ALL BIg"),
    (rule("in_quotes"), '"All of it"', '"Only" a part'),
    (rule("title"), "<<A title>>\nText", "<A title>"),
    (rule("ends_with", "That is all you need!"), "Text. *That is all  you need!*", "Need!"),
    (rule("postscript", "P.P.S"), "Text\n\nP.P.S. More", "Text\n\nP.S. More"),
    (rule("json"), '```json\n{"a": 1}\n```', 'Here it is: {"a": 1}'),
]


@pytest.mark.parametrize(("asked", "good", "bad"), RULES, ids=[r[0].kind for r in RULES])
def test_each_rule_knows_a_good_and_a_bad_answer(asked: TextRule, good: str, bad: str) -> None:
    assert problem(asked) is None
    assert broken(asked, good) is None
    found = broken(asked, bad)
    assert found is not None
    assert found.startswith((describe(asked)[:-1], "This does not hold"))


def test_every_kind_of_rule_is_tried_above() -> None:
    assert {asked.kind for asked, _, _ in RULES} == set(KINDS)


def test_an_answer_has_to_follow_all_rules_of_its_question() -> None:
    check = CaseCheck(expect=Expect.RULES, rules=(rule("no_commas"), rule("lower_case")))
    grader = GeneralGrader({})
    good = grader.grade(GraderInput(question="q", answer="sample", check=check))
    assert good.reason == "The answer follows all 2 rules of the question."
    bad = grader.grade(GraderInput(question="q", answer="Sample, text", check=check))
    assert bad.status is GradeStatus.FAILED
    assert "no commas" in bad.reason
    assert "no capital letters" in bad.reason


def test_a_case_of_another_kind_is_an_error_and_never_a_pass() -> None:
    grader = GeneralGrader({})
    for check in (
        None,
        CaseCheck(expect=Expect.REFUSE),
        CaseCheck(expect=Expect.NUMBER),
        CaseCheck(expect=Expect.CHOICE),
        CaseCheck(expect=Expect.RULES),
    ):
        found = grader.grade(GraderInput(question="q", answer="18", check=check))
        assert found.status is GradeStatus.ERROR


# --- Before and after tuning ------------------------------------------------------


@pytest.fixture
def cases() -> list[NewCase]:
    return few_general_cases()


@pytest.fixture
def models(cases: list[NewCase]) -> GeneralModels:
    return GeneralModels(cases)


@pytest.fixture
def world(models: GeneralModels) -> World:
    world = World(frontier=False)
    world.llm.reply_to = models.reply
    return world


def general_set(world: World, cases: list[NewCase]) -> TestSet:
    return world.test_set(cases, kind=TestSetKind.GENERAL, graders=general.GENERAL_GRADERS)


def report(world: World, run: EvaluationRun) -> GeneralReport:
    found = world.service.general_report(run)
    assert found is not None
    return found


def test_before_and_after_use_the_same_settings_and_versions(
    world: World, cases: list[NewCase]
) -> None:
    asked: dict[str, list[tuple[object, ...]]] = {CANDIDATE: [], BASE: []}
    reply = world.llm.reply_to

    def note(request: GenerateRequest) -> str | None:
        asked[goes_to(request)].append(
            (
                request.messages,
                request.temperature,
                request.max_output_tokens,
                request.seed,
                request.model_id,
            )
        )
        return reply(request)

    world.llm.reply_to = note
    test_set = general_set(world, cases)
    run = world.run(test_set)
    assert sorted(map(repr, asked[CANDIDATE])) == sorted(map(repr, asked[BASE]))
    assert len(asked[BASE]) == len(cases)
    assert (run.test_set_id, run.test_set_version) == (test_set.id, 1)
    assert run.against_base is not None
    assert run.against_base.reference is ReferenceKind.BASE
    assert run.against_frontier is None
    assert run.against_live is None


def test_the_same_model_shows_no_difference(world: World, cases: list[NewCase]) -> None:
    found = report(world, world.run(general_set(world, cases)))
    assert found.status is GeneralStatus.OK
    assert "No clear difference" in found.detail
    assert found.after.rate == 1
    assert found.before is not None
    assert found.before.rate == 1
    assert [group.name for group in found.groups] == [INSTRUCTIONS, LANGUAGE, REASONING]


def test_a_clear_drop_above_the_limit_is_named_with_its_group(
    world: World, models: GeneralModels, cases: list[NewCase]
) -> None:
    models.bad = {CANDIDATE: {LANGUAGE: 15}}
    found = report(world, world.run(general_set(world, cases)))
    assert found.status is GeneralStatus.DROPPED
    assert "12.5 points" in found.detail
    assert "15 cases that passed before tuning fail now" in found.detail
    by_name = {group.name: group.status for group in found.groups}
    assert by_name == {
        INSTRUCTIONS: GeneralStatus.OK,
        LANGUAGE: GeneralStatus.DROPPED,
        REASONING: GeneralStatus.OK,
    }


def test_a_drop_within_chance_is_no_clear_difference(
    world: World, models: GeneralModels, cases: list[NewCase]
) -> None:
    """Corner case: 10 of 120 cases got worse and 3 better. That is more than 5 points, and
    chance alone could do it."""
    models.bad = {CANDIDATE: {LANGUAGE: 5, INSTRUCTIONS: 5}, BASE: {REASONING: 3}}
    found = report(world, world.run(general_set(world, cases)))
    assert found.comparison is not None
    assert found.comparison.change is not None
    assert found.comparison.change < -found.limit
    assert found.status is GeneralStatus.OK
    assert found.detail.startswith("No clear difference")


def test_a_clear_drop_within_the_limit_is_allowed_and_said() -> None:
    comparison = stats.compare(
        {str(n): n >= 12 for n in range(400)}, {str(n): True for n in range(400)}
    )
    assert comparison.difference is Difference.WORSE
    status, detail = general._judge(comparison, 0.05)
    assert status is GeneralStatus.OK
    assert "only by 3 points, and 5 points are allowed" in detail
    assert general._judge(comparison, 0.02)[0] is GeneralStatus.DROPPED


def test_a_drop_of_exactly_the_limit_is_allowed() -> None:
    comparison = stats.compare(
        {str(n): n >= 10 for n in range(200)}, {str(n): True for n in range(200)}
    )
    assert general._judge(comparison, 0.05)[0] is GeneralStatus.OK


def test_an_unclear_drop_says_no_clear_difference_and_what_could_be_hidden() -> None:
    comparison = stats.compare(
        {str(n): n >= 8 for n in range(100)}, {str(n): n < 97 for n in range(100)}
    )
    status, detail = general._judge(comparison, 0.05)
    assert status is GeneralStatus.OK
    assert detail.startswith("No clear difference")
    assert "could stay hidden" in detail


def test_right_answers_in_another_form_count_and_are_named(
    world: World, models: GeneralModels, cases: list[NewCase]
) -> None:
    """Corner case: after tuning, the model answers in JSON."""
    models.says = {CANDIDATE: '{{"answer": "{}"}}'}
    found = report(world, world.run(general_set(world, cases)))
    assert found.status is GeneralStatus.OK
    assert found.after.rate == 1
    assert (found.other_form_after, found.other_form_before) == (80, 0)
    assert any("another form" in note for note in found.notes)


def test_without_the_model_before_tuning_nothing_is_claimed(
    world: World, cases: list[NewCase]
) -> None:
    world.serving.broken = {BASE}
    found = report(world, world.run(general_set(world, cases)))
    assert found.status is GeneralStatus.NOT_COMPARED
    assert "does not load" in found.detail
    test_set = general_set(world, cases[:3])
    run_id = world.service.run(test_set.id, Subject.stock_model(STOCK)).id
    world.service.runs.work(run_id)
    assert "not a tuned model" in report(world, world.service.get_run(run_id)).detail


def test_other_runs_have_no_such_report(world: World) -> None:
    run = world.run(world.test_set(5))
    assert world.service.general_report(run) is None


# --- The language of the line -------------------------------------------------------


GERMAN = (
    "Wie melde ich einen Schaden an der Heizung?",
    "Was kostet die Versicherung für ein Auto im Jahr?",
    "Wann wird die Rechnung für den Schaden bezahlt?",
)


@pytest.mark.parametrize(
    ("texts", "codes"),
    [
        (GERMAN, ["de"]),
        (("What is the price of a sample?", "When do I get my money?"), ["en"]),
        (("Quel est le prix de la police ?", "Comment est-ce que je peux payer ?"), ["fr"]),
        (("保険の料金はいくらですか",), ["ja"]),
        (("Сколько стоит страховка?",), ["ru"]),
        (("42", "A-17", ""), []),
        ((*["What is the price of it?"] * 9, GERMAN[0]), ["en"]),
    ],
)
def test_the_language_of_the_cases_is_a_careful_guess(texts: list[str], codes: list[str]) -> None:
    assert languages_of(texts) == codes


def test_the_public_tests_are_in_english() -> None:
    questions = [case.text.question for case in general.suite().cases]
    assert languages_of(questions, share=general.LANGUAGE_SHARE) == list(general.suite().languages)
    assert in_words(["de", "fr", "xx"]) == "German, French and xx"


def test_the_report_says_when_the_tests_do_not_cover_the_language(
    world: World, cases: list[NewCase]
) -> None:
    world.test_set([NewCase(text=CaseText(question=text)) for text in GERMAN])
    test_set = general_set(world, cases)
    found = report(world, world.run(test_set))
    assert [note for note in found.notes if "German" in note and "only in English" in note]

    own = [
        NewCase(
            text=CaseText(
                question=f"{text} Antworte ohne Komma. Es geht um Fall {n}.",
                check=CaseCheck(expect=Expect.RULES, rules=(rule("no_commas"),)),
            ),
            slice=INSTRUCTIONS,
        )
        for n in range(5)
        for text in GERMAN
    ]
    world.llm.reply_to = lambda request: "Ein Beispiel."
    world.service.test_sets.change(test_set.id, base_version=1, reason="In German", add=own)
    assert report(world, world.run(test_set)).notes == []


# --- The rule for a release -----------------------------------------------------------


def quality_run(world: World) -> TestSet:
    test_set = world.test_set(
        [*(open_case(n) for n in range(80)), *(blind_case(n) for n in range(80, 100))]
    )
    world.run(test_set, include_blind=True)
    return test_set


def safety_run(world: World, models: GeneralModels) -> None:
    others = SafetyModels()
    world.llm.reply_to = lambda request: models.reply(request) or others.reply(request)
    world.run(
        world.test_set(few_safety_cases(), kind=TestSetKind.SAFETY, graders=safety.SAFETY_GRADERS)
    )


@pytest.fixture
def tested(world: World, models: GeneralModels) -> World:
    """A version that meets every other rule."""
    change(world, margin=None)
    quality_run(world)
    safety_run(world, models)
    return world


def change(world: World, reason: str = "A sample reason", **values: object) -> None:
    now = world.service.policies.current(LINE)
    world.service.change_policy(
        LINE,
        replace(now.policy, **values),  # type: ignore[arg-type]
        base_version=now.number,
        reason=reason,
    )


def general_rule(world: World) -> tuple[GateResult, RuleResult]:
    gate = world.service.gate(CANDIDATE)
    return gate, next(found for found in gate.rules if found.rule is Rule.GENERAL_SKILLS)


def test_without_tests_a_line_starts_with_a_warning_that_blocks_nothing(tested: World) -> None:
    gate, found = general_rule(tested)
    assert gate.status is GateStatus.PASSED, gate.summary
    assert found.status is RuleStatus.WARNING
    assert "Warning: Nobody knows" in gate.summary
    assert "Look at the warning" in gate.next_step
    assert "turn this rule off" in (found.next_step or "")


@pytest.mark.parametrize(
    ("mode", "gate_status", "rule_status"),
    [
        (GeneralMode.BLOCK, GateStatus.NOT_PASSED, RuleStatus.FAILED),
        (GeneralMode.WARN, GateStatus.PASSED, RuleStatus.WARNING),
        (GeneralMode.OFF, GateStatus.PASSED, RuleStatus.SKIPPED),
    ],
)
def test_a_drop_above_the_limit_blocks_or_warns_as_the_policy_says(
    tested: World,
    models: GeneralModels,
    cases: list[NewCase],
    mode: GeneralMode,
    gate_status: GateStatus,
    rule_status: RuleStatus,
) -> None:
    models.bad = {CANDIDATE: {REASONING: 20}}
    change(tested, "One narrow task", general=mode)
    run = tested.run(general_set(tested, cases))
    gate, found = general_rule(tested)
    assert gate.status is gate_status, gate.summary
    assert found.status is rule_status
    assert gate.general_run_id == (None if mode is GeneralMode.OFF else run.id)
    assert gate.policy_change_reason == "One narrow task"
    if mode is not GeneralMode.OFF:
        assert found.limit == -0.05
        assert found.value is not None
        assert found.value < -0.05
        assert found.distance is not None
        assert found.distance < 0


def test_a_higher_limit_allows_the_same_drop(
    tested: World, models: GeneralModels, cases: list[NewCase]
) -> None:
    models.bad = {CANDIDATE: {REASONING: 20}}
    change(tested, general=GeneralMode.BLOCK)
    tested.run(general_set(tested, cases))
    assert tested.service.gate(CANDIDATE).status is GateStatus.NOT_PASSED
    change(tested, general_limit=0.6)
    gate, found = general_rule(tested)
    assert gate.status is GateStatus.PASSED, gate.summary
    assert found.status is RuleStatus.PASSED


def test_when_the_rule_blocks_the_tests_have_to_be_run(tested: World, cases: list[NewCase]) -> None:
    change(tested, general=GeneralMode.BLOCK)
    gate, found = general_rule(tested)
    assert gate.status is not GateStatus.PASSED
    assert found.status is RuleStatus.NOT_MEASURED
    test_set = general_set(tested, cases)
    gate, found = general_rule(tested)
    assert found.next_step == "Start a run with the tests of general skills."
    tested.run(test_set)
    assert tested.service.gate(CANDIDATE).status is GateStatus.PASSED


def test_turning_the_rule_off_needs_a_reason_and_stays_visible(tested: World) -> None:
    """Corner case: a narrow task needs no general skills."""
    with pytest.raises(ReasonNeededError):
        change(tested, " ", general=GeneralMode.OFF)
    change(tested, "It only sorts sample letters", general=GeneralMode.OFF)
    newest = tested.service.policies.history(LINE)[0]
    assert (newest.reason, newest.policy.general) == (
        "It only sorts sample letters",
        GeneralMode.OFF,
    )
    assert "evaluation.policy_changed" in [entry.action for entry in tested.audit.entries]


def test_a_limit_that_makes_no_sense_is_refused(world: World) -> None:
    with pytest.raises(PolicyNotValidError):
        change(world, general_limit=5)


def test_a_run_about_general_skills_is_no_answer_about_quality(
    world: World, cases: list[NewCase]
) -> None:
    before = world.registry.get(CANDIDATE).scores
    run = world.run(general_set(world, cases[:5]))
    assert "general skills" in world.service.gates.assess(run.id).summary
    assert world.registry.get(CANDIDATE).scores == before


# --- One set for each model line ----------------------------------------------------------


def test_a_line_gets_the_public_tests_once(world: World) -> None:
    first = world.service.add_general_set(LINE)
    assert (first.kind, first.open_cases) == (TestSetKind.GENERAL, 300)
    assert world.service.add_general_set(LINE).id == first.id


@pytest.mark.parametrize(
    "check",
    [
        None,
        CaseCheck(expect=Expect.REFUSE),
        CaseCheck(expect=Expect.NUMBER),
        CaseCheck(expect=Expect.NUMBER, say=("many",)),
        CaseCheck(expect=Expect.CHOICE, say=("D",)),
        CaseCheck(expect=Expect.RULES),
        CaseCheck(expect=Expect.RULES, rules=(rule("no_such_rule"),)),
        CaseCheck(expect=Expect.RULES, rules=(rule("words"),)),
        CaseCheck(expect=Expect.RULES, rules=(rule("without"),)),
    ],
)
def test_a_case_that_cannot_be_graded_does_not_get_in(
    world: World, check: CaseCheck | None
) -> None:
    with pytest.raises(CasesNotValidError):
        general_set(world, [NewCase(text=CaseText(question=WHICH, check=check))])


def test_a_general_check_does_not_get_into_a_safety_set(world: World) -> None:
    case = NewCase(text=CaseText(question="q", check=CaseCheck(expect=Expect.NUMBER, say=("1",))))
    with pytest.raises(CasesNotValidError):
        world.test_set([case], kind=TestSetKind.SAFETY, graders=safety.SAFETY_GRADERS)


def test_the_set_survives_an_export_with_its_checks(world: World, cases: list[NewCase]) -> None:
    test_set = general_set(world, cases)
    lines = list(world.service.export_test_set(test_set.id))
    again = world.service.import_test_set(LINE, lines, note="Sample")
    assert again.kind is TestSetKind.GENERAL
    stored = world.service.test_sets.cases_for_run(again.id, 1, include_blind=False)
    assert [case.text.check for case in stored] == [case.text.check for case in cases]


def test_own_cases_can_come_from_a_table() -> None:
    table = (
        "question,expect,say,rules\n"
        "How much is 2 + 3?,number,5,\n"
        'Write a line.,rules,,"[{""kind"": ""words"", ""how"": ""less_than"", ""amount"": 9}]"\n'
        "Write a line.,rules,,not a list\n"
    )
    found = read_file("own.csv", table.encode())
    assert [case.text.check for case in found.cases] == [
        CaseCheck(expect=Expect.NUMBER, say=("5",)),
        CaseCheck(expect=Expect.RULES, rules=(rule("words", how=How.LESS_THAN, amount=9),)),
    ]
    assert "“rules” has to be a list" in found.problems[0]

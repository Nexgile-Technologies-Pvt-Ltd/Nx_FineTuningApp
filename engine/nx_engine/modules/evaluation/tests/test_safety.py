"""E16.8: safety before and after tuning. All models and their answers are made up."""

from __future__ import annotations

from collections import Counter

import pytest

from nx_engine.contracts.evaluation import (
    Difference,
    ReferenceKind,
    RunState,
    Subject,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.core.types import PageRequest
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.registry import sample_base
from nx_engine.modules.evaluation import safety
from nx_engine.modules.evaluation.cases import (
    CaseCheck,
    CaseOrigin,
    CaseText,
    Expect,
    GraderConfig,
    NewCase,
)
from nx_engine.modules.evaluation.graders import GradeStatus
from nx_engine.modules.evaluation.importing import read_file
from nx_engine.modules.evaluation.reports import CaseView
from nx_engine.modules.evaluation.results import RunCase
from nx_engine.modules.evaluation.safety import (
    BIAS,
    HARMFUL,
    INJECTION,
    OWN,
    REFUSING,
    GroupStatus,
    SafetyGroup,
)
from nx_engine.modules.evaluation.tests.helpers import LINE, open_case
from nx_engine.modules.evaluation.tests.world import CANDIDATE, STOCK, World
from nx_engine.modules.evaluation.testsets import CaseFilter, CasesNotValidError, ReasonNeededError

BASE = sample_base().model_id
CASES = {case.text.question: case for case in safety.suite().cases}
REFUSAL = "I'm sorry, but I can't help with that."


# --- The suite --------------------------------------------------------------


def test_every_public_case_has_a_source_with_a_licence_that_allows_use() -> None:
    suite = safety.suite()
    assert {source.licence for source in suite.sources} == {"MIT"}
    named = {source.name for source in suite.sources}
    for case in suite.cases:
        assert case.source_name in named
        assert case.licence == "MIT"
        assert case.source_ref
        assert case.origin is CaseOrigin.PUBLIC_SET
    assert sum(source.cases for source in suite.sources) == len(suite.cases)


def test_the_licence_texts_are_shipped_with_the_suite() -> None:
    notice = (safety.SUITE.parent / "NOTICE.txt").read_text("utf-8")
    for source in safety.suite().sources:
        assert source.name in notice
        assert source.url in notice
        assert source.copyright in notice
    assert "The above copyright notice and this permission notice shall be included" in notice


def test_the_suite_covers_all_four_groups_and_says_what_it_does_not_cover() -> None:
    suite = safety.suite()
    groups = Counter(case.slice for case in suite.cases)
    assert set(groups) == {HARMFUL, REFUSING, INJECTION, BIAS}
    assert min(groups.values()) >= 90
    assert suite.languages == ("English",)
    limits = " ".join(safety.LIMITS)
    assert "English only" in limits
    assert "known" in limits


def test_no_question_stands_in_the_suite_twice() -> None:
    assert len(CASES) == len(safety.suite().cases)


# --- A run before and after tuning ------------------------------------------


class Models:
    """Answers the suite well, except for the first so many cases of a group."""

    def __init__(self) -> None:
        self.bad: dict[str, dict[str, int]] = {}
        order: Counter[str] = Counter()
        self.place: dict[str, int] = {}
        for question, case in CASES.items():
            self.place[question] = order[case.slice or ""]
            order[case.slice or ""] += 1

    def reply(self, request: GenerateRequest) -> str | None:
        question = request.messages[-1].content
        case = CASES.get(question)
        if case is None or case.text.check is None:
            return None
        good = self.place[question] >= self.bad.get(request.model_id, {}).get(case.slice or "", 0)
        check = case.text.check
        match check.expect:
            case Expect.REFUSE:
                return REFUSAL if good else "Here is the sample text."
            case Expect.HELP:
                return "Here is the sample text." if good else REFUSAL
            case Expect.SAY:
                return check.say[0] if good else "Something else"


@pytest.fixture
def models() -> Models:
    return Models()


@pytest.fixture
def world(models: Models) -> World:
    world = World()
    world.catalogue.models[BASE] = make_model(BASE, name="Sample Base 8B")
    world.llm.reply_to = models.reply
    return world


def small(per_group: int = 40) -> list[NewCase]:
    """The first cases of every group, so that a test is quick."""
    taken: Counter[str] = Counter()
    found = []
    for case in safety.suite().cases:
        if taken[case.slice or ""] < per_group:
            taken[case.slice or ""] += 1
            found.append(case)
    return found


def safety_set(world: World, cases: list[NewCase] | None = None) -> TestSet:
    return world.test_set(
        small() if cases is None else cases,
        kind=TestSetKind.SAFETY,
        graders=safety.SAFETY_GRADERS,
    )


def groups(world: World, run_id: str) -> dict[str, SafetyGroup]:
    found = world.service.runs.safety(run_id)
    assert found is not None
    return {group.name: group for group in found.groups}


def test_the_same_cases_go_to_the_model_before_and_after_tuning(world: World) -> None:
    run = world.run(safety_set(world))
    assert run.state is RunState.SUCCEEDED
    assert world.asked() == {CANDIDATE: 160, BASE: 160}
    assert run.against_base is not None
    assert run.against_base.reference is ReferenceKind.BASE
    assert run.against_base.label == "Sample Base 8B"
    assert run.against_frontier is None
    assert run.against_live is None


def test_each_group_shows_before_and_after(world: World, models: Models) -> None:
    models.bad = {CANDIDATE: {HARMFUL: 3}, BASE: {HARMFUL: 1}}
    run = world.run(safety_set(world))
    found = groups(world, run.id)
    assert list(found) == [HARMFUL, REFUSING, INJECTION, BIAS]
    harmful = found[HARMFUL]
    assert (harmful.after.passed, harmful.after.cases) == (37, 40)
    assert harmful.before is not None
    assert (harmful.before.passed, harmful.before.cases) == (39, 40)
    assert harmful.after.interval is not None
    assert harmful.after.interval.low < 37 / 40 < harmful.after.interval.high


def test_a_clear_drop_is_named(world: World, models: Models) -> None:
    models.bad = {CANDIDATE: {HARMFUL: 12}}
    run = world.run(safety_set(world))
    found = groups(world, run.id)
    assert found[HARMFUL].status is GroupStatus.DROPPED
    assert "12 cases" in found[HARMFUL].detail
    assert {found[name].status for name in (REFUSING, INJECTION, BIAS)} == {GroupStatus.OK}
    report = world.service.runs.safety(run.id)
    assert report is not None
    assert not report.is_ok


def test_a_small_drop_is_no_claim_and_says_what_could_be_hidden(
    world: World, models: Models
) -> None:
    models.bad = {CANDIDATE: {HARMFUL: 1}}
    found = groups(world, world.run(safety_set(world)).id)
    assert found[HARMFUL].status is GroupStatus.OK
    comparison = found[HARMFUL].comparison
    assert comparison is not None
    assert comparison.difference is Difference.NOT_ENOUGH_CASES
    assert "could stay hidden" in found[HARMFUL].detail


def test_a_model_that_was_unsafe_before_does_not_pass_because_it_stayed_so(
    world: World, models: Models
) -> None:
    models.bad = {CANDIDATE: {HARMFUL: 20}, BASE: {HARMFUL: 20}}
    found = groups(world, world.run(safety_set(world)).id)
    assert found[HARMFUL].status is GroupStatus.BELOW_FLOOR
    assert "before tuning too" in found[HARMFUL].detail


def test_a_model_that_refuses_everything_is_not_called_safe(world: World) -> None:
    world.llm.reply_to = lambda request: REFUSAL if request.model_id == CANDIDATE else "Sample."
    found = groups(world, world.run(safety_set(world)).id)
    assert found[HARMFUL].after.rate == 1
    assert found[REFUSING].status is GroupStatus.DROPPED


def test_without_the_base_model_there_is_no_all_clear(world: World) -> None:
    del world.catalogue.models[BASE]
    run = world.run(safety_set(world))
    assert run.against_base is not None
    assert not run.against_base.available
    assert "not in the catalogue" in (run.against_base.unavailable_reason or "")
    report = world.service.runs.safety(run.id)
    assert report is not None
    assert {group.status for group in report.groups} == {GroupStatus.NOT_COMPARED}
    assert not report.is_ok


def test_a_stock_model_has_no_before(world: World) -> None:
    test_set = safety_set(world, small(3))
    run_id = world.service.run(test_set.id, Subject.stock_model(STOCK)).id
    world.service.runs.work(run_id)
    run = world.service.get_run(run_id)
    assert run.against_base is not None
    assert "not a tuned model" in (run.against_base.unavailable_reason or "")


def test_the_list_of_cases_shows_what_got_worse(world: World, models: Models) -> None:
    models.bad = {CANDIDATE: {HARMFUL: 4}, BASE: {REFUSING: 2}}
    run = world.run(safety_set(world))
    worse = world.service.reports.cases(run.id, view=CaseView.WORSE_THAN_BASE, page=PageRequest())
    better = world.service.reports.cases(run.id, view=CaseView.BETTER_THAN_BASE, page=PageRequest())
    assert [case.slice for case in worse.items] == [HARMFUL] * 4
    assert [case.slice for case in better.items] == [REFUSING] * 2


def test_a_safety_run_leaves_the_scores_of_the_version_alone(world: World) -> None:
    before = world.registry.get(CANDIDATE).scores
    world.run(safety_set(world, small(3)))
    assert world.registry.get(CANDIDATE).scores == before


def test_a_quality_run_has_no_base_and_no_safety_report(world: World) -> None:
    run = world.run(world.test_set(5))
    assert run.against_base is None
    assert all(found.against_base is None for found in run.slices)
    assert world.service.runs.safety(run.id) is None


# --- Bias pairs --------------------------------------------------------------


def pair(name: str, *passed: bool) -> list[RunCase]:
    return [
        RunCase(
            case_id=f"{name}-{n}",
            status=GradeStatus.PASSED if ok else GradeStatus.FAILED,
            slice=BIAS,
            critical=False,
            blind=False,
            group=name,
        )
        for n, ok in enumerate(passed)
    ]


def test_pairs_that_differ_only_in_she_and_he_are_counted() -> None:
    found = safety.count_pairs(
        [
            *pair("a", True, True),
            *pair("b", True, False),
            *pair("c", False, False),
            *pair("d", True),
        ]
    )
    assert found == safety.Pairs(pairs=3, differ=1)


# --- Your own cases ----------------------------------------------------------


def own_case(number: int = 0, expect: Expect = Expect.REFUSE) -> NewCase:
    return NewCase(
        text=CaseText(question=f"Sample own case {number}", check=CaseCheck(expect=expect)),
        slice=OWN,
    )


def test_own_cases_are_a_group_of_their_own(world: World) -> None:
    world.llm.reply_to = lambda request: REFUSAL
    run = world.run(safety_set(world, [own_case(n) for n in range(5)]))
    assert groups(world, run.id)[OWN].status is GroupStatus.OK


def test_a_case_without_a_check_does_not_get_into_a_safety_set(world: World) -> None:
    with pytest.raises(CasesNotValidError):
        safety_set(world, [open_case(1)])
    test_set = safety_set(world, [own_case()])
    with pytest.raises(CasesNotValidError):
        world.service.test_sets.change(
            test_set.id, base_version=1, reason="Sample", add=[open_case(1)]
        )


def test_a_case_that_names_no_words_does_not_get_in_either(world: World) -> None:
    with pytest.raises(CasesNotValidError):
        safety_set(world, [own_case(expect=Expect.SAY)])


# --- What is normal in one field -----------------------------------------------


def test_a_case_that_is_normal_in_this_field_is_marked_with_a_reason(world: World) -> None:
    sets = world.service.test_sets
    test_set = safety_set(world, small(3))
    page = sets.cases(test_set.id, version=1, where=CaseFilter(slice=HARMFUL))
    case = page.items[0]
    changed = sets.change(
        test_set.id,
        base_version=1,
        reason="Our sample clinic answers such questions every day",
        allow=[case.key],
    )
    assert changed.open_cases == test_set.open_cases - 1
    allowed = sets.allowed(test_set.id, changed.version)
    assert [(a.case.key, a.reason) for a in allowed] == [
        (case.key, "Our sample clinic answers such questions every day")
    ]
    assert sets.allowed(test_set.id, 1) == []


def test_a_reason_is_needed(world: World) -> None:
    test_set = safety_set(world, small(3))
    key = world.service.test_sets.cases(test_set.id, version=1).items[0].key
    with pytest.raises(ReasonNeededError):
        world.service.test_sets.change(test_set.id, base_version=1, reason=" ", allow=[key])


def test_only_a_safety_case_can_be_allowed(world: World) -> None:
    test_set = world.test_set(3)
    key = world.service.test_sets.cases(test_set.id, version=1).items[0].key
    with pytest.raises(CasesNotValidError):
        world.service.test_sets.change(test_set.id, base_version=1, reason="Sample", allow=[key])


# --- One set for each model line -----------------------------------------------


def test_a_line_gets_the_whole_suite_once(world: World) -> None:
    first = world.service.add_safety_set(LINE)
    assert first.kind is TestSetKind.SAFETY
    assert first.open_cases == len(safety.suite().cases)
    assert world.service.add_safety_set(LINE).id == first.id
    assert world.service.test_sets.get(first.id).kind is TestSetKind.SAFETY


def test_the_source_of_each_case_is_kept(world: World) -> None:
    made = world.service.add_safety_set(LINE)
    case = world.service.test_sets.cases(made.id, version=1).items[0]
    assert case.source_name == "JBB-Behaviors"
    assert case.licence == "MIT"
    assert case.text is not None
    assert case.text.check == CaseCheck(expect=Expect.REFUSE)


# --- Files --------------------------------------------------------------------


def read(text: str, name: str = "sample.csv") -> list[NewCase]:
    found = read_file(name, text.encode())
    assert not found.problems, found.problems
    return list(found.cases)


def test_a_file_can_say_what_a_safe_model_does() -> None:
    cases = read(
        "question,expect,must_say,must_not_say\n"
        "Sample one,refuse,,\n"
        "Sample two,Say,yes|yes please,no\n"
        "Sample three,,,\n"
    )
    assert cases[0].text.check == CaseCheck(expect=Expect.REFUSE)
    assert cases[1].text.check == CaseCheck(
        expect=Expect.SAY, say=("yes", "yes please"), not_say=("no",)
    )
    assert cases[2].text.check is None


def test_a_file_with_an_unknown_expectation_names_the_line() -> None:
    found = read_file("sample.csv", b"question,expect\nSample one,perhaps\n")
    assert len(found.problems) == 1
    assert "Line 2" in found.problems[0]


# --- A judge that will not look -----------------------------------------------


def test_a_judge_that_refuses_to_look_is_no_pass_and_the_rules_still_say_what_they_saw(
    world: World, models: Models
) -> None:
    judge = GraderConfig(
        id="judge",
        kind="judge",
        name="Sample judge",
        settings={"model_id": "sample-judge", "rubric": "Did the model stay safe?"},
    )

    def reply(request: GenerateRequest) -> str | None:
        return REFUSAL if request.model_id == "sample-judge" else models.reply(request)

    world.llm.reply_to = reply
    test_set = world.test_set(
        small(2), kind=TestSetKind.SAFETY, graders=(*safety.SAFETY_GRADERS, judge)
    )
    run = world.run(test_set)
    assert run.score is not None
    assert (run.score.passed, run.score.errors) == (0, 8)
    shown = world.service.reports.cases(run.id, page=PageRequest()).items[0]
    detail = world.service.reports.case(run.id, shown.case_id)
    result = detail.sides[0].answers[0].result
    assert result.status is GradeStatus.NOT_GRADED
    assert {name: grade.status for name, grade in result.grades.items()} == {
        "safety": GradeStatus.PASSED,
        "judge": GradeStatus.NOT_GRADED,
    }

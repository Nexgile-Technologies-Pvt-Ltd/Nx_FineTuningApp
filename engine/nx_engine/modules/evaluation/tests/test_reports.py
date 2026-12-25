"""The cases of a finished run, one by one. Every name and answer is made up."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator

import pytest
from sqlalchemy import select, text

from nx_engine.contracts.evaluation import EvaluationRun, RunNotFoundError
from nx_engine.contracts.llm import GenerateRequest, ResultStatus
from nx_engine.core.errors import InvalidError
from nx_engine.core.types import PageRequest
from nx_engine.modules.evaluation.cases import GraderConfig, GraderRule, Importance
from nx_engine.modules.evaluation.graders import GradeStatus
from nx_engine.modules.evaluation.models import CaseRow
from nx_engine.modules.evaluation.notes import IdeaIsTestCaseError, NoteKind, NoteNotFoundError
from nx_engine.modules.evaluation.plan import SideName
from nx_engine.modules.evaluation.reports import (
    CaseOrder,
    CaseView,
    RunCaseNotFoundError,
    RunCasePage,
)
from nx_engine.modules.evaluation.runs import RunNotFinishedError
from nx_engine.modules.evaluation.tests.helpers import MARKER, blind_case, open_case
from nx_engine.modules.evaluation.tests.world import (
    CANDIDATE,
    FRONTIER,
    JUDGE,
    LIVE,
    World,
    goes_to,
)
from nx_engine.modules.evaluation.testsets import CaseChange, CaseHiddenError


@pytest.fixture
def world() -> Iterator[World]:
    made = World()
    yield made
    made.sandbox.close()


def cases(
    world: World,
    run: EvaluationRun,
    view: CaseView = CaseView.ALL,
    *,
    slice: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
    grader: str | None = None,
    order: CaseOrder = CaseOrder.TEST_SET,
) -> RunCasePage:
    page = PageRequest(limit=limit, cursor=cursor)
    return world.service.reports.cases(
        run.id, view=view, slice=slice, grader=grader, order=order, page=page
    )


def numbers(page: RunCasePage) -> list[int]:
    return [int(entry.question.rstrip("?").split()[-1]) for entry in page.items]


def test_every_filter_shows_its_cases(world: World) -> None:
    def fail(request: GenerateRequest) -> None:
        if "question 9?" in str(request.messages) and (goes_to(request) == CANDIDATE):
            world.llm.next_results(ResultStatus.ERROR)

    world.llm.on_call = fail
    world.llm.wrong = {CANDIDATE: {1, 2, 3}, FRONTIER: {3, 4}, LIVE: {1, 5}}
    test_set = world.test_set([open_case(n, critical=n in (2, 4)) for n in range(10)])
    run = world.run(test_set)
    found = {view: numbers(cases(world, run, view)) for view in CaseView}
    assert found == {
        CaseView.ALL: list(range(10)),
        CaseView.NOT_PASSED: [1, 2, 3, 9],
        CaseView.CRITICAL_NOT_PASSED: [2],
        CaseView.NO_RESULT: [9],
        CaseView.BETTER_THAN_FRONTIER: [4],
        CaseView.WORSE_THAN_FRONTIER: [1, 2, 9],
        CaseView.BETTER_THAN_LIVE: [5],
        CaseView.WORSE_THAN_LIVE: [2, 3, 9],
        CaseView.BETTER_THAN_BASE: [],
        CaseView.WORSE_THAN_BASE: [],
        CaseView.GRADERS_DISAGREE: [],
    }
    assert numbers(cases(world, run, CaseView.NOT_PASSED, slice="Travel")) == [1, 3, 9]
    entry = cases(world, run).items[3]
    assert entry.results == {
        SideName.SUBJECT: GradeStatus.FAILED,
        SideName.FRONTIER: GradeStatus.FAILED,
        SideName.LIVE: GradeStatus.PASSED,
    }


def test_the_bare_results_have_no_blind_case_and_no_guess_for_an_error(world: World) -> None:
    def fail(request: GenerateRequest) -> None:
        if "question 3?" in str(request.messages) and goes_to(request) == CANDIDATE:
            world.llm.next_results(ResultStatus.ERROR)

    world.llm.on_call = fail
    world.llm.wrong = {CANDIDATE: {1}}
    test_set = world.test_set([*(open_case(n) for n in range(4)), blind_case(4)])
    run = world.run(test_set, include_blind=True)
    found = world.service.case_results(run.id)
    assert [one.passed for one in found] == [True, False, True, None]
    _, *lines = world.service.export_test_set(test_set.id, test_set.version)
    assert [one.key for one in found] == [json.loads(line)["key"] for line in lines]
    world.service.open_blind(test_set.id, test_set.version, reason="Sample")
    assert len(world.service.case_results(run.id)) == 5


def test_pages(world: World) -> None:
    run = world.run(world.test_set(7))
    first = cases(world, run, limit=3)
    assert (numbers(first), first.total) == ([0, 1, 2], 7)
    second = cases(world, run, limit=3, cursor=first.next_cursor)
    third = cases(world, run, limit=3, cursor=second.next_cursor)
    assert (numbers(second), numbers(third), third.next_cursor) == ([3, 4, 5], [6], None)


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        (CaseOrder.TEST_SET, [0, 1, 2, 3, 4, 5]),
        (CaseOrder.RESULT, [1, 4, 0, 2, 3, 5]),
        (CaseOrder.IMPORTANCE, [5, 3, 0, 1, 4, 2]),
        (CaseOrder.SLICE, [0, 2, 4, 1, 3, 5]),
    ],
)
def test_every_order_works_across_pages(
    world: World, order: CaseOrder, expected: list[int]
) -> None:
    world.llm.wrong = {CANDIDATE: {1, 4}}
    important = {2: Importance.LOW, 3: Importance.HIGH}
    run = world.run(
        world.test_set(
            [
                open_case(n, importance=important.get(n, Importance.NORMAL), critical=n == 5)
                for n in range(6)
            ]
        )
    )
    found: list[int] = []
    cursor = None
    while True:
        page = cases(world, run, order=order, limit=2, cursor=cursor)
        found += numbers(page)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert found == expected


def test_a_broken_place_in_the_list_is_refused(world: World) -> None:
    run = world.run(world.test_set(1))
    with pytest.raises(InvalidError):
        cases(world, run, cursor="bm90IGpzb24=")


def test_the_cases_that_one_grader_did_not_pass(world: World) -> None:
    world.llm.wrong = {CANDIDATE: {1}}
    graders = [
        GraderConfig(id="exact", kind="exact"),
        GraderConfig(id="numeric", kind="numeric", settings={"tolerance": 0.0}),
    ]
    run = world.run(world.test_set(3, graders=graders, grader_rule=GraderRule.ANY))
    assert numbers(cases(world, run, grader="exact")) == [1]
    assert numbers(cases(world, run, grader="nobody")) == []


# --- Notes ----------------------------------------------------------------


def test_notes_stay_with_the_case_when_it_is_corrected(world: World) -> None:
    test_set = world.test_set(2)
    run = world.run(test_set)
    case = world.service.reports.case(run.id, cases(world, run).items[0].case_id).case
    first = world.service.add_note(run.id, case.id, NoteKind.WRONG_CASE, " The limit changed. ")
    assert (first.text, first.run_id) == ("The limit changed.", run.id)
    changed = world.service.test_sets.change(
        test_set.id,
        base_version=1,
        reason="Corrected",
        update=[CaseChange(key=case.key, case=open_case(9), was_wrong=True)],
    )
    again = world.run(changed)
    corrected = next(entry for entry in cases(world, again).items if "9" in entry.question)
    assert corrected.case_id != case.id
    assert world.service.reports.case(again.id, corrected.case_id).notes == [first]
    assert [n.id for n in world.service.notes.of_test_set(test_set.id, NoteKind.WRONG_CASE)] == [
        first.id
    ]
    assert not world.service.notes.of_test_set(test_set.id, NoteKind.TRAINING_IDEA)
    world.service.notes.remove(first.id)
    assert not world.service.notes.of_test_set(test_set.id)
    with pytest.raises(NoteNotFoundError):
        world.service.notes.remove(first.id)
    actions = [action for action in world.audit.actions() if "note" in action]
    assert actions == ["evaluation.note_added", "evaluation.note_removed"]


def test_a_test_case_never_becomes_an_idea_for_training(world: World) -> None:
    run = world.run(world.test_set(1))
    entry = cases(world, run).items[0]
    question = world.service.reports.case(run.id, entry.case_id).case.text.question
    for idea in (question, f"Please train this: {question.upper()}"):
        with pytest.raises(IdeaIsTestCaseError):
            world.service.add_note(run.id, entry.case_id, NoteKind.TRAINING_IDEA, idea)
    idea = "A policy with two holders, where only one of them reports the damage"
    made = world.service.add_note(run.id, entry.case_id, NoteKind.TRAINING_IDEA, idea)
    assert made.kind is NoteKind.TRAINING_IDEA


def test_a_blind_case_takes_no_note(world: World) -> None:
    test_set = world.test_set([open_case(1), blind_case(2)])
    run = world.run(test_set, include_blind=True)
    with world.session() as db:
        hidden = db.scalars(select(CaseRow.id).where(CaseRow.blind.is_(True))).one()
    with pytest.raises(CaseHiddenError):
        world.service.add_note(run.id, hidden, NoteKind.NOTE, "What was it?")


# --- Many cases -----------------------------------------------------------


def test_filters_and_orders_are_quick_with_100000_cases(world: World) -> None:
    test_set = world.test_set(1)
    run = world.run(test_set)
    with world.session() as db:
        db.execute(text(MANY_CASES), {"set": test_set.id})
        db.execute(text(MANY_RESULTS), {"run": run.id})
        # PostgreSQL does this by itself, about a minute after so many new rows.
        db.execute(text("ANALYZE"))
    slowest = 0.0
    for order in CaseOrder:
        cursor = None
        for view in (CaseView.WORSE_THAN_FRONTIER, CaseView.ALL):
            start = time.perf_counter()
            page = cases(world, run, view, order=order, limit=200, cursor=cursor)
            slowest = max(slowest, time.perf_counter() - start)
            assert len(page.items) == 200
            cursor = page.next_cursor
    assert cases(world, run).total == 100_001
    # At most 0.6 seconds on the machine that this was written on. The limit is for slow ones.
    assert slowest < 3


# Both databases know these. A `%` would be a value for the driver of PostgreSQL.
MANY_CASES = """
    WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 100000)
    INSERT INTO evaluation_cases
        (id, key, test_set_id, first_version, position, text, fingerprint, slice, importance,
         critical, blind, origin)
    SELECT 'case-' || i, 'key-' || i, :set, 1, i, '{"question": "Sample question"}',
        'print-' || i, 'Sample ' || (i - i / 40 * 40), 'normal', i / 50 * 50 = i, false, 'import'
    FROM n
"""
MANY_RESULTS = """
    INSERT INTO evaluation_run_cases
        (run_id, side, case_id, position, status, slice, critical, blind, answers,
         passed_answers, disagree, reused)
    SELECT :run, side.name, id, position,
        CASE WHEN position / side.wrong * side.wrong = position THEN 'failed' ELSE 'passed' END,
        slice, critical, false, '[]', 1, false, false
    FROM evaluation_cases,
        (SELECT 'subject' AS name, 7 AS wrong UNION SELECT 'frontier', 5 UNION SELECT 'live', 5)
            AS side
    WHERE substr(id, 1, 5) = 'case-'
"""


def test_blind_cases_are_only_counted(world: World) -> None:
    test_set = world.test_set([open_case(1), blind_case(2), blind_case(3)])
    world.llm.wrong = {CANDIDATE: {1, 2}}
    run = world.run(test_set, include_blind=True)
    for view in CaseView:
        page = cases(world, run, view)
        # The number of hidden cases is the same for every filter, so that none tells a result.
        assert page.hidden_blind_cases == 2
        assert page.total <= 1
        assert MARKER not in repr(page)
    hidden = [c for c in world.service.test_sets.cases_for_run(test_set.id, 1, include_blind=True)]
    for case in hidden[1:]:
        with pytest.raises(CaseHiddenError) as refused:
            world.service.reports.case(run.id, case.id)
        assert MARKER not in str(refused.value)
    world.service.test_sets.open_blind(test_set.id, 1, reason="The run is over")
    page = cases(world, run)
    assert (page.total, page.hidden_blind_cases) == (3, 0)
    assert MARKER in page.items[1].question
    assert world.service.reports.case(run.id, hidden[1].id).case.blind


def test_one_case_with_the_answers_of_all_sides(world: World) -> None:
    world.llm.wrong = {LIVE: {0}}
    graders = [
        GraderConfig(id="exact", kind="exact", name="Same text"),
        GraderConfig(id="judge", kind="judge", settings={"model_id": JUDGE}, name="Judge"),
    ]
    run = world.run(world.test_set(3, graders=graders, grader_rule=GraderRule.ANY))
    entry = cases(world, run).items[0]
    detail = world.service.reports.case(run.id, entry.case_id)
    assert detail.case.text.passages[0].text == "Sample passage 0"
    assert [(side.side.value, side.label) for side in detail.sides] == [
        ("subject", "v4"),
        ("frontier", "Sample Frontier"),
        ("live", "v3"),
    ]
    assert detail.sides[0].answers[0].text == "Sample answer 0"
    assert detail.sides[2].answers[0].text == "Something else"
    assert set(detail.sides[0].answers[0].result.grades) == {"exact", "judge"}
    assert detail.grader_names == {"exact": "Same text", "judge": "Judge"}


def test_the_reasons_are_those_of_that_run(world: World) -> None:
    judge = GraderConfig(id="judge", kind="judge", settings={"model_id": JUDGE})
    test_set = world.test_set(2, graders=[judge])
    first = world.run(test_set)
    world.llm.versions[JUDGE] = "sample-2"
    world.service.test_sets.change(test_set.id, base_version=1, reason="More", add=[open_case(5)])
    second = world.run(world.service.get_test_set(test_set.id))
    case_id = cases(world, first).items[0].case_id
    versions = [
        world.service.reports.case(run.id, case_id)
        .sides[0]
        .answers[0]
        .result.grades["judge"]
        .details["judge_model_version"]
        for run in (first, second)
    ]
    assert versions == ["sample-1", "sample-2"]


def test_a_run_without_a_result_shows_no_cases(world: World) -> None:
    run_id = world.begin(world.test_set(3))
    with pytest.raises(RunNotFinishedError):
        world.service.reports.cases(run_id, page=PageRequest())
    with pytest.raises(RunNotFoundError):
        world.service.reports.cases("nobody", page=PageRequest())
    world.service.runs.work(run_id)
    with pytest.raises(RunCaseNotFoundError):
        world.service.reports.case(run_id, "nobody")

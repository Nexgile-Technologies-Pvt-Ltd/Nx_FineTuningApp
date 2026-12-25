"""The cases of a finished run, one by one. Every name and answer is made up."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from nx_engine.contracts.evaluation import EvaluationRun, RunNotFoundError
from nx_engine.contracts.llm import ResultStatus
from nx_engine.core.types import PageRequest
from nx_engine.modules.evaluation.cases import GraderConfig, GraderRule
from nx_engine.modules.evaluation.graders import GradeStatus
from nx_engine.modules.evaluation.plan import SideName
from nx_engine.modules.evaluation.reports import CaseView, RunCaseNotFoundError, RunCasePage
from nx_engine.modules.evaluation.runs import RunNotFinishedError
from nx_engine.modules.evaluation.tests.helpers import MARKER, blind_case, open_case
from nx_engine.modules.evaluation.tests.world import CANDIDATE, FRONTIER, JUDGE, LIVE, World
from nx_engine.modules.evaluation.testsets import CaseHiddenError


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
) -> RunCasePage:
    page = PageRequest(limit=limit, cursor=cursor)
    return world.service.reports.cases(run.id, view=view, slice=slice, page=page)


def numbers(page: RunCasePage) -> list[int]:
    return [int(entry.question.rstrip("?").split()[-1]) for entry in page.items]


def test_every_filter_shows_its_cases(world: World) -> None:
    def fail(request: object) -> None:
        if "question 9?" in str(getattr(request, "messages", "")) and (
            getattr(request, "model_id", None) == CANDIDATE
        ):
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
        CaseView.GRADERS_DISAGREE: [],
    }
    assert numbers(cases(world, run, CaseView.NOT_PASSED, slice="Travel")) == [1, 3, 9]
    entry = cases(world, run).items[3]
    assert entry.results == {
        SideName.SUBJECT: GradeStatus.FAILED,
        SideName.FRONTIER: GradeStatus.FAILED,
        SideName.LIVE: GradeStatus.PASSED,
    }


def test_pages(world: World) -> None:
    run = world.run(world.test_set(7))
    first = cases(world, run, limit=3)
    assert (numbers(first), first.total) == ([0, 1, 2], 7)
    second = cases(world, run, limit=3, cursor=first.next_cursor)
    third = cases(world, run, limit=3, cursor=second.next_cursor)
    assert (numbers(second), numbers(third), third.next_cursor) == ([3, 4, 5], [6], None)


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

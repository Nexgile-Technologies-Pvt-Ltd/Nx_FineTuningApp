"""The stage of a model line, and what goes when somebody deletes the line."""

from __future__ import annotations

from sqlalchemy import func, select

from nx_engine.contracts.evaluation import RunState, TestSetKind
from nx_engine.contracts.projects import LineAction, Stage, StageState, StageStatus
from nx_engine.contracts.registry import VersionStatus
from nx_engine.fakes.projects import FRAUD_LINE_ID as OTHER_LINE
from nx_engine.modules.evaluation import safety
from nx_engine.modules.evaluation.models import Base, KeyRow
from nx_engine.modules.evaluation.policy import ReleasePolicy
from nx_engine.modules.evaluation.tests.helpers import LINE, blind_case, open_case
from nx_engine.modules.evaluation.tests.test_judges import Sample, answers
from nx_engine.modules.evaluation.tests.world import (
    CANDIDATE,
    LIVE,
    SafetyModels,
    World,
    few_safety_cases,
)


def status(world: World, line_id: str = LINE) -> StageStatus:
    return world.service.line.stage_status(line_id, Stage.EVALUATE)


def rows(world: World) -> dict[str, int]:
    with world.session() as db:
        return {
            name: db.scalar(select(func.count()).select_from(table)) or 0
            for name, table in Base.metadata.tables.items()
            if name != KeyRow.__tablename__
        }


def test_the_stage_before_the_first_version_leads_to_the_runs_of_the_line() -> None:
    world = World()
    world.test_set([open_case(1)])
    world.registry.versions.clear()
    waiting = status(world)
    assert (waiting.state, waiting.screen_path) == (
        StageState.WAITING,
        f"/evaluation/runs?line={LINE}",
    )


def test_the_stage_goes_from_no_test_set_to_a_passed_version() -> None:
    world = World()
    world.llm.reply_to = SafetyModels().reply
    before = status(world)
    assert (before.state, before.screen_path) == (
        StageState.NOT_STARTED,
        f"/evaluation?line={LINE}",
    )

    cases = [
        *(open_case(n, critical=n < 5) for n in range(80)),
        *(blind_case(n) for n in range(100, 120)),
    ]
    test_set = world.test_set(cases)
    newest = world.registry.get(CANDIDATE)
    for version in world.registry.list_versions(LINE).items:
        if version.number > newest.number:
            world.registry.versions.pop(version.id)
    waiting = status(world)
    assert waiting.state is StageState.WAITING
    assert waiting.reason.startswith(newest.name)
    assert waiting.changed_at is None

    run_id = world.begin(test_set, newest.id, include_blind=True)
    running = status(world)
    assert running.state is StageState.RUNNING
    assert [run.run_id for run in running.active_runs] == [run_id]
    world.service.runs.pause(run_id)
    assert status(world).state is StageState.NEEDS_ATTENTION
    assert "is paused" in status(world).reason
    world.service.runs.resume(run_id)
    world.service.runs.work(run_id)

    half = status(world)  # Without the safety set nothing can be released.
    assert half.state is StageState.NEEDS_ATTENTION
    assert half.next_step
    safe = world.test_set(
        few_safety_cases(), kind=TestSetKind.SAFETY, graders=safety.SAFETY_GRADERS
    )
    world.run(safe, newest.id)
    done = status(world)
    assert (done.state, done.next_step) == (StageState.DONE, None)
    assert done.changed_at is not None
    assert done.screen_path == f"/evaluation/versions/{newest.id}"

    world.service.test_sets.change(
        test_set.id, base_version=1, reason="Sample", add=[open_case(200)], put_in_use=True
    )
    assert status(world).state is StageState.OUT_OF_DATE


def test_a_line_without_a_trained_version_waits_for_one() -> None:
    world = World()
    world.test_set(5)
    for version in world.registry.list_versions(LINE).items:
        world.registry.versions.pop(version.id)
    assert status(world).state is StageState.WAITING
    assert "No version of the model has been trained yet." in status(world).reason


def test_what_runs_stops_a_deletion_and_an_archive() -> None:
    world = World()
    line = world.service.line
    assert not line.blockers(LINE, LineAction.DELETE)
    run_id = world.begin(world.test_set(5))
    for action in LineAction:
        (blocker,) = line.blockers(LINE, action)
        assert "has not ended" in blocker.reason
        assert not line.blockers(OTHER_LINE, action)
    world.service.cancel_run(run_id)
    assert not line.blockers(LINE, LineAction.DELETE)


def test_a_comparison_of_a_judge_stops_a_deletion() -> None:
    sample = Sample(answers())
    sample.run()
    sample.draw()
    sample.label()
    check = sample.service.compare_judge(sample.test_set.id, "judge")
    line = sample.service.line
    assert [it.reason for it in line.blockers(LINE, LineAction.DELETE)] == [
        "A judge is being compared with people."
    ]
    sample.service.judges.work(check.id)
    assert not line.blockers(LINE, LineAction.DELETE)


def test_a_deleted_line_leaves_nothing_behind() -> None:
    sample = Sample(answers())
    sample.all()
    world = sample.world
    world.choose_frontier()
    world.service.change_policy(
        LINE,
        ReleasePolicy(),
        base_version=world.service.policies.current(LINE).number,
        reason="Sample",
    )
    sample.run(CANDIDATE)
    world.service.gate(CANDIDATE)
    other = world.service.test_sets.create(
        line_id=OTHER_LINE, name="Sample: stays", cases=[open_case(1)]
    )
    line = world.service.line
    held = {it.kind: it.count for it in line.holdings(LINE)}
    assert held == {
        "test sets": 1,
        "test runs with their answers": 2,
        "answers that people judged": 80,
        "decisions about releases": 1,
    }
    world.service.test_sets.check_overlap(sample.test_set.id, 1)
    assert sample.test_set.id in world.datasets._cases
    line.delete_line(LINE)
    assert sample.test_set.id not in world.datasets._cases
    assert {name: count for name, count in rows(world).items() if count} == {
        "evaluation_test_sets": 1,
        "evaluation_test_set_versions": 1,
        "evaluation_cases": 1,
    }
    assert world.service.get_test_set(other.id).open_cases == 1
    assert not line.holdings(LINE)
    line.delete_line(LINE)  # Nothing is left, and that is no error.
    assert status(world).state is StageState.NOT_STARTED


def test_a_version_that_is_out_of_use_does_not_count() -> None:
    world = World()
    world.test_set(5)
    newest = world.registry.list_versions(LINE, limit=1).items[0]
    assert newest.status is not VersionStatus.RETIRED
    assert newest.id != LIVE
    world.registry.set_status(newest.id, VersionStatus.RETIRED, reason="Sample")
    assert not status(world).reason.startswith(f"{newest.name}:")


def test_a_run_that_waits_says_so() -> None:
    world = World()
    test_set = world.test_set(5)
    first, second = world.begin(test_set), world.begin(test_set, LIVE)
    assert status(world).reason == "2 tests wait or run."
    assert {run.run_id for run in status(world).active_runs} == {first, second}
    world.service.runs.work(first)
    assert world.service.get_run(first).state is RunState.SUCCEEDED
    assert "has done 0 of" in status(world).reason

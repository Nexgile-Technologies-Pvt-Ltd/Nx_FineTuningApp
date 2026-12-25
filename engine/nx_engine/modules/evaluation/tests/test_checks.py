"""E16.11: one call for a build pipeline that says whether a version may be released."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from nx_engine.contracts.evaluation import RunState, TestSet, TestSetKind
from nx_engine.contracts.registry import RegistryError
from nx_engine.modules.evaluation import safety
from nx_engine.modules.evaluation.checks import CheckState, NoTestSetError, ReleaseCheck
from nx_engine.modules.evaluation.tests.helpers import blind_case, file_db, open_case
from nx_engine.modules.evaluation.tests.world import (
    CANDIDATE,
    OTHER_CANDIDATE,
    STOCK,
    SafetyModels,
    World,
    few_safety_cases,
)


@pytest.fixture
def world() -> Iterator[World]:
    made = World()
    made.llm.reply_to = SafetyModels().reply
    yield made
    made.sandbox.close()


def both_sets(world: World) -> tuple[TestSet, TestSet]:
    cases = [open_case(n, critical=n < 5) for n in range(80)]
    return (
        world.test_set([*cases, *(blind_case(n) for n in range(80, 100))]),
        world.test_set(few_safety_cases(), kind=TestSetKind.SAFETY, graders=safety.SAFETY_GRADERS),
    )


def start(world: World, version: str = CANDIDATE) -> ReleaseCheck:
    return world.service.checks.start(version, trigger="Pipeline 1")


def work(world: World, check: ReleaseCheck) -> ReleaseCheck:
    """Do the runs to their end, as the thread of the app would."""
    for test in check.runs:
        if test.run_id is not None and test.state is RunState.QUEUED:
            world.service.runs.work(test.run_id)
    return world.service.checks.read(check.version_id)


def test_one_call_starts_what_the_rules_ask_for_and_a_good_version_passes(world: World) -> None:
    quality, safe = both_sets(world)
    assert world.service.checks.read(CANDIDATE).state is CheckState.NOT_STARTED
    begun = start(world)
    assert (begun.state, begun.finished, begun.passed) == (CheckState.RUNNING, False, False)
    assert [run.test_set_id for run in begun.runs] == [quality.id, safe.id]
    runs = [world.service.get_run(run.run_id or "") for run in begun.runs]
    assert [run.included_blind for run in runs] == [True, False]

    done = work(world, begun)
    assert (done.state, done.finished, done.passed) == (CheckState.PASSED, True, True)
    assert done.gate.passed and done.summary == done.gate.summary


def test_a_bad_version_does_not_pass_and_the_answer_says_why(world: World) -> None:
    both_sets(world)
    world.llm.wrong[CANDIDATE] = {1, 2}
    done = work(world, start(world))
    assert (done.state, done.finished, done.passed) == (CheckState.NOT_PASSED, True, False)
    assert done.summary and any(not rule.is_ok for rule in done.gate.rules)


def test_the_result_can_be_asked_for_later_and_after_a_restart(world: World) -> None:
    both_sets(world)
    begun = start(world)
    work(world, begun)
    world.open()
    later = world.service.checks.read(CANDIDATE)
    assert later.passed
    assert [run.run_id for run in later.runs] == [run.run_id for run in begun.runs]


def test_a_second_pipeline_gets_the_same_runs(world: World) -> None:
    both_sets(world)
    first = start(world)
    second = world.service.checks.start(CANDIDATE, trigger="Pipeline 2")
    assert [run.run_id for run in second.runs] == [run.run_id for run in first.runs]
    work(world, first)
    third = start(world)
    assert third.passed and [r.run_id for r in third.runs] == [r.run_id for r in first.runs]
    assert len(world.service.list_runs(first.line_id)) == 2


def test_two_pipelines_at_the_same_moment_share_one_run(tmp_path: Path) -> None:
    together = threading.Barrier(2)

    def ask(number: int) -> list[str | None]:
        together.wait()
        check = shared.service.checks.start(CANDIDATE, trigger=f"Pipeline {number}")
        return [run.run_id for run in check.runs]

    with file_db(tmp_path / "two.db") as session:
        shared = World(session=session)
        quality, _ = both_sets(shared)
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(ask, (1, 2))
        assert first == second
        assert len(shared.service.list_runs(quality.line_id)) == 2
        # The blind cases were used once and not twice.
        assert len(shared.service.test_sets.blind_uses(quality.id)) == 1
        shared.sandbox.close()


def test_the_run_of_a_person_counts_too(world: World) -> None:
    quality, safe = both_sets(world)
    by_hand = [world.run(quality, include_blind=True).id, world.run(safe).id]
    check = start(world)
    assert check.passed and [run.run_id for run in check.runs] == by_hand


def test_a_run_without_the_blind_part_is_not_enough(world: World) -> None:
    quality, _ = both_sets(world)
    by_hand = world.run(quality)
    assert start(world).runs[0].run_id != by_hand.id


def test_a_run_that_failed_is_started_again(world: World) -> None:
    both_sets(world)
    first = start(world)
    for run in first.runs:
        world.service.cancel_run(run.run_id or "")
    stopped = world.service.checks.read(CANDIDATE)
    assert (stopped.state, stopped.finished) == (CheckState.STOPPED, True)
    assert "cancelled" in stopped.summary and stopped.next_step
    again = start(world)
    assert again.runs[0].run_id != first.runs[0].run_id
    assert work(world, again).passed


def test_another_frontier_model_or_a_new_test_set_version_needs_new_runs(world: World) -> None:
    quality, _ = both_sets(world)
    first = work(world, start(world))
    world.choose_frontier(STOCK)
    second = start(world)
    assert second.runs[0].run_id != first.runs[0].run_id
    # The safety cases are not compared with the frontier model, so that run still fits.
    assert second.runs[1].run_id == first.runs[1].run_id
    work(world, second)
    world.service.test_sets.change(
        quality.id, base_version=quality.version, reason="One more", add=[open_case(100)]
    )
    third = start(world)
    assert third.runs[0].run_id != second.runs[0].run_id


def test_a_reference_that_could_not_answer_does_not_start_the_same_run_again(
    world: World,
) -> None:
    both_sets(world)
    first = start(world)
    run_id = first.runs[0].run_id or ""
    row = world.service.runs.row(run_id)
    # As the runner does when the frontier model cannot be reached: it leaves the plan.
    with world.session() as db:
        stored = db.merge(row)
        assert row.plan is not None and len(row.plan["sides"]) == 3
        stored.plan = {**row.plan, "sides": row.plan["sides"][:1]}
    assert start(world).runs[0].run_id == run_id


def test_without_a_test_set_nothing_starts(world: World) -> None:
    with pytest.raises(NoTestSetError):
        start(world)
    check = world.service.checks.read(CANDIDATE)
    assert (check.state, check.passed) == (CheckState.NOT_STARTED, False)
    with pytest.raises(RegistryError):
        world.service.checks.read("unknown")


def test_each_version_has_its_own_check(world: World) -> None:
    both_sets(world)
    assert work(world, start(world)).passed
    other = world.service.checks.read(OTHER_CANDIDATE)
    assert (other.state, other.passed) == (CheckState.NOT_STARTED, False)


def test_a_paused_run_says_so(world: World) -> None:
    both_sets(world)
    world.service.runs.pause(start(world).runs[0].run_id or "")
    paused = world.service.checks.read(CANDIDATE)
    assert (paused.state, paused.finished) == (CheckState.PAUSED, False)
    assert "paused" in paused.summary

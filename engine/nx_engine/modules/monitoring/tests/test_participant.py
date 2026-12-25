"""What the page of a project shows about the last stage of a model line."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from nx_engine.contracts.monitoring import WatchSchedule
from nx_engine.contracts.projects import LineAction, LineParticipant, Stage, StageState
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID
from nx_engine.modules.monitoring.participant import MonitorStage

from .support import GOOD, Part, World


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    world = World(tmp_path / "test.db")
    world.tick()
    yield world
    world.database.close()


def state_of(world: World, line_id: str = CLAIMS_LINE_ID) -> tuple[StageState, str]:
    status = MonitorStage(world.service).stage_status(line_id, Stage.MONITOR)
    assert status.screen_path == f"/monitoring/lines/{line_id}"
    return status.state, status.reason or ""


def test_the_stage(world: World) -> None:
    assert isinstance(MonitorStage(world.service), LineParticipant)
    assert state_of(world, FRAUD_LINE_ID) == (
        StageState.WAITING,
        "No version answers real users.",
    )
    assert state_of(world)[0] is StageState.WAITING
    world.service.check_now(CLAIMS_LINE_ID)
    world.tick()
    assert state_of(world)[0] is StageState.RUNNING
    world.evaluation.finish_all()
    world.tick()
    assert state_of(world)[0] is StageState.DONE
    world.check(Part("Motor", 40))
    assert state_of(world)[0] is StageState.NEEDS_ATTENTION
    world.check(*GOOD)
    world.every(WatchSchedule(is_on=False, off_reason="The server moves."))
    assert state_of(world)[0] is StageState.NEEDS_ATTENTION


def test_a_line_with_a_running_check_is_not_deleted(world: World) -> None:
    stage = MonitorStage(world.service)
    assert list(stage.blockers(CLAIMS_LINE_ID, LineAction.DELETE)) == []
    world.service.check_now(CLAIMS_LINE_ID)
    [blocker] = stage.blockers(CLAIMS_LINE_ID, LineAction.DELETE)
    assert "v3" in blocker.reason
    world.tick()
    world.evaluation.finish_all()
    world.tick()
    assert {it.kind: it.count for it in stage.holdings(CLAIMS_LINE_ID)} == {"checks": 1}
    stage.delete_line(CLAIMS_LINE_ID)
    assert list(stage.holdings(CLAIMS_LINE_ID)) == []


def test_a_line_with_an_open_refresh_is_not_deleted(world: World) -> None:
    stage = MonitorStage(world.service)
    world.library.change(3, p4="The limit is 40 days now.")
    world.service.start_refresh(CLAIMS_LINE_ID)
    [blocker] = stage.blockers(CLAIMS_LINE_ID, LineAction.DELETE)
    assert blocker.reason == "A refresh of v3 is not finished."
    [run] = stage.stage_status(CLAIMS_LINE_ID, Stage.MONITOR).active_runs
    assert run.name == "Refresh of v3"

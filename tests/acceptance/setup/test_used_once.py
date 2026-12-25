"""The real `traces` and the real `evaluation` together: a conversation that is for training never
gets into a test set (TRC-6). The tests of each module use a stand-in of the other one.
ALL DATA IS MADE UP."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.traces import CaseSide
from nx_engine.fakes.traces import FakeTraces
from nx_engine.modules.evaluation.cases import CaseText, GraderRule, NewCase
from nx_engine.modules.evaluation.conversations import UsedForTrainingError
from nx_engine.modules.evaluation.tests.helpers import LINE
from nx_engine.modules.evaluation.tests.world import World
from nx_engine.modules.traces.tests.contract_checks import AGENT, CAR, ROOF, START, request, take
from nx_engine.modules.traces.tests.standins import World as TracesWorld


def create(world: World, *questions: str) -> None:
    world.service.create_test_set(
        line_id=LINE,
        name="Sample",
        cases=[NewCase(text=CaseText(question=asked, reference="Sample")) for asked in questions],
        graders=None,
        grader_rule=GraderRule.ALL,
        system_prompt=None,
        blind_run_limit=10,
    )


def test_each_conversation_is_for_one_side_only(tmp_path: Path) -> None:
    world = World()
    projects: Projects = world.projects
    project_id = projects.get_line(LINE).project_id
    source = TracesWorld.with_agents(tmp_path)
    source.add_agent(AGENT, project_id)
    traces = source.traces
    world.traces = cast(FakeTraces, traces)
    later = START + timedelta(minutes=1)
    take(
        traces,
        request("r1", ROOF, project_id=project_id),
        request("r2", CAR, at=later, project_id=project_id),
    )
    car, roof = traces.list_traces().items
    traces.use_for([roof.id], CaseSide.TRAINING, used_by="Sample questions, version 1")
    traces.use_for([car.id], CaseSide.TESTING, used_by="Sample test set")

    with pytest.raises(UsedForTrainingError) as refused:
        create(world, CAR, f"  {ROOF.upper()}!! ")
    assert refused.value.problems == ("Case 2.",)
    create(world, CAR, "Where is my bill for this month?")

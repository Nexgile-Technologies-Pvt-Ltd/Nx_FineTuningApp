"""Agents, lines and versions are shown with their names."""

from __future__ import annotations

from nx_engine.modules.traces.samples import BalanceBy
from nx_engine.modules.traces.tests.standins import World


def test_every_part_of_a_sample_has_a_name() -> None:
    world = World.with_agents()
    names = world.traces.names
    version = next(iter(world.versions.versions.values()))
    [line] = [
        it for it in world.projects.list_lines(version.project_id) if it.id == version.line_id
    ]
    project = version.project_id
    assert names.of_parts(project, BalanceBy.VERSION, [version.id, "gone", ""]) == {
        version.id: f"{line.name}, {version.name}",
        "gone": "gone",
        "": "Not known",
    }
    assert names.of_parts(project, BalanceBy.OUTCOME, ["failed"]) == {"failed": "No answer"}
    assert names.of_parts(project, BalanceBy.MODEL, ["sample-model"]) == {
        "sample-model": "sample-model"
    }
    assert names.of_lines("no-such-project") == {}
    assert names.of_versions("no-such-project", [version.id]) == {version.id: version.name}

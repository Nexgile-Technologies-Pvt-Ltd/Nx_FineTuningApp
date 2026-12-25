"""The way from documents to approved rows. All numbers are made up."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.projects import (
    CountedUnit,
    LostItem,
    Projects,
    RowScope,
    RowStep,
    Stage,
    StepLoss,
)
from nx_engine.core import registry
from nx_engine.core.db import Database
from nx_engine.core.settings import Settings
from nx_engine.modules.projects.pipeline import OWNERS
from nx_engine.modules.projects.service import ProjectsService

from .support import a_line, a_project


class Counter:
    """Plays `sources`, `curation` or `datasets`."""

    def __init__(self, module: str, *steps: RowStep) -> None:
        self._module = module
        self.steps = list(steps)
        self.lost: list[LostItem] = []
        self.asked: list[RowScope] = []
        self.breaks = False

    @property
    def module(self) -> str:
        return self._module

    def row_steps(self, scope: RowScope) -> Sequence[RowStep]:
        self.asked.append(scope)
        if self.breaks:
            raise RuntimeError("made to fail")
        return self.steps

    def lost_items(
        self, scope: RowScope, step_id: str, loss_id: str, *, after: str | None, limit: int
    ) -> Sequence[LostItem]:
        ids = [item.id for item in self.lost]
        start = ids.index(after) + 1 if after else 0
        return self.lost[start : start + limit]


def step(stage: Stage, unit: CountedUnit, start: int, step_id: str = "s", **losses: int) -> RowStep:
    return RowStep(
        id=step_id,
        stage=stage,
        title=f"Sample {stage}",
        unit=unit,
        start=start,
        losses=[StepLoss(id=name, reason=f"Sample {name}", count=n) for name, n in losses.items()],
    )


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Only the parts that a test registers count here."""
    return replace(settings, disable_modules=settings.disable_modules | set(OWNERS.values()))


@pytest.fixture
def projects(workspace: Database) -> ProjectsService:
    service = registry.get(Projects)
    assert isinstance(service, ProjectsService)
    return service


@pytest.fixture
def url(projects: ProjectsService) -> str:
    line = projects.create_line(projects.create_project(a_project()).id, a_line())
    return f"/api/v1/projects/lines/{line.id}/row-steps"


def ask(client: TestClient, url: str, **more: Any) -> dict[str, Any]:
    answer = client.get(url, params=more)
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    for one in found["steps"]:
        assert one["start"] == one["left"] + sum(loss["count"] for loss in one["losses"])
    return found


def test_the_steps_add_up_and_name_what_they_count(
    client: TestClient, projects: ProjectsService, url: str
) -> None:
    projects.register(Counter("sources", step(Stage.CONNECT, CountedUnit.DOCUMENT, 100, broken=4)))
    curation = Counter(
        "curation",
        step(Stage.CURATE, CountedUnit.DOCUMENT, 90, "documents", copy=10, held=0),
        step(Stage.CURATE, CountedUnit.PASSAGE, 1200, "passages", short=200),
    )
    projects.register(curation)
    rows = Counter("datasets", step(Stage.BUILD_DATASET, CountedUnit.ROW, 3000, rejected=600))
    projects.register(rows)
    version_id = "01a00000-0000-7000-8000-000000000001"
    found = ask(client, url, version_id=version_id)
    assert rows.asked[-1].version_id == version_id
    assert found["missing"] == []
    assert [(one["unit"], one["start"], one["left"]) for one in found["steps"]] == [
        ("document", 100, 96),
        ("document", 96, 80),
        ("passage", 1200, 1000),
        ("row", 3000, 2400),
    ]
    # Six documents came out of the first step and did not reach the second one yet.
    assert [(loss["reason"], loss["count"]) for loss in found["steps"][1]["losses"]] == [
        ("Sample copy", 10),
        ("Not looked at yet", 6),
    ]
    assert [one["too_many"] for one in found["steps"]] == [0, 0, 0, 0]


def test_says_when_a_step_got_more_than_the_one_before_has_left(
    client: TestClient, projects: ProjectsService, url: str
) -> None:
    projects.register(Counter("sources", step(Stage.CONNECT, CountedUnit.DOCUMENT, 100, broken=4)))
    projects.register(Counter("curation", step(Stage.CURATE, CountedUnit.DOCUMENT, 98)))
    [_, second] = ask(client, url)["steps"]
    assert (second["start"], second["too_many"]) == (98, 2)


def test_names_the_parts_that_did_not_count(
    client: TestClient, projects: ProjectsService, url: str
) -> None:
    broken = Counter("sources")
    broken.breaks = True
    projects.register(broken)
    impossible = step(Stage.CURATE, CountedUnit.DOCUMENT, 5, copy=9)
    projects.register(Counter("curation", impossible))
    found = ask(client, url)
    assert found["steps"] == []
    assert [one["module"] for one in found["missing"]] == ["sources", "curation", "datasets"]
    assert "could not count" in found["missing"][0]["reason"]
    assert "lost more than it had" in found["missing"][1]["reason"]
    assert "does not count yet" in found["missing"][2]["reason"]


def test_lists_lost_items_with_every_reason(
    client: TestClient, projects: ProjectsService, url: str
) -> None:
    datasets = Counter("datasets", step(Stage.BUILD_DATASET, CountedUnit.ROW, 9, rejected=3))
    datasets.lost = [
        LostItem(id=str(at), name=f"Sample row {at}", reasons=("No source", "Too short"))
        for at in range(3)
    ]
    projects.register(datasets)
    wanted = {"module": "datasets", "step_id": "s", "loss_id": "rejected", "limit": "2"}
    first = client.get(f"{url}/items", params=wanted).json()
    assert [one["name"] for one in first["items"]] == ["Sample row 0", "Sample row 1"]
    assert first["items"][0]["reasons"] == ["No source", "Too short"]
    more = client.get(f"{url}/items", params=wanted | {"cursor": first["next_cursor"]}).json()
    assert [one["id"] for one in more["items"]] == ["2"]
    assert more["next_cursor"] is None
    nobody = client.get(f"{url}/items", params=wanted | {"module": "sources"})
    assert (nobody.status_code, nobody.json()["code"]) == (404, "projects.loss_not_found")

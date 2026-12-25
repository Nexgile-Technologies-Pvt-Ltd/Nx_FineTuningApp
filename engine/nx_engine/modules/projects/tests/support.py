"""Helpers for the tests of `projects`."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineHolding,
    Stage,
    StageState,
    StageStatus,
)
from nx_engine.core import db
from nx_engine.fakes.projects import FakeProjects
from nx_engine.modules.projects import names
from nx_engine.modules.projects.models import LineRow, ProjectRow
from nx_engine.modules.projects.service import LineDraft, ProjectDraft, ProjectsService, create


def real_with_sample_data() -> ProjectsService:
    """The real module, filled with the projects and lines of the stand-in."""
    sample = FakeProjects()
    with db.session() as session:
        for project in sample.projects.values():
            session.add(
                ProjectRow(
                    id=project.id,
                    name=project.name,
                    name_key=names.key_of(project.name),
                    business_unit=project.business_unit,
                    owner_name=project.owner_name,
                    created_at=project.created_at,
                    updated_at=project.updated_at,
                )
            )
        session.flush()
        for line in sample.lines.values():
            session.add(
                LineRow(
                    id=line.id,
                    project_id=line.project_id,
                    name=line.name,
                    name_key=names.key_of(line.name),
                    task_description=line.task_description,
                    owner_name=line.owner_name,
                    stage=line.stage.value,
                    created_at=line.created_at,
                    updated_at=line.updated_at,
                    archived_at=line.archived_at,
                )
            )
    return create()


def a_project(name: str = "Sample: Claims", **more: object) -> ProjectDraft:
    values: dict[str, object] = {"business_unit": "Sample Insurance", "owner_name": "Sample Owner"}
    return ProjectDraft(name=name, **(values | more))  # type: ignore[arg-type]


def a_line(name: str = "Sample: Triage", task: str = "Sort a claim into a queue.") -> LineDraft:
    return LineDraft(name=name, task_description=task, owner_name="Sample Owner")


class Keeper:
    """A module that keeps things for lines and projects, as `datasets` or `serving` do."""

    def __init__(self, module: str = "keeper", stages: Sequence[Stage] = ()) -> None:
        self._module = module
        self._stages = tuple(stages)
        self.blocking: dict[str, list[LineBlocker]] = {}
        self.keeping: dict[str, list[LineHolding]] = {}
        self.deleted: list[str] = []
        self.asked: list[tuple[str, LineAction]] = []
        self.breaks = False
        self.states: dict[tuple[str, Stage], StageStatus] = {}

    @property
    def module(self) -> str:
        return self._module

    @property
    def stages(self) -> Sequence[Stage]:
        return self._stages

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        if self.breaks:
            raise RuntimeError("made to fail")
        return self.states.get(
            (line_id, stage),
            StageStatus(stage=stage, state=StageState.NOT_STARTED, reason="Nothing yet."),
        )

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        self.asked.append((line_id, action))
        if self.breaks:
            raise RuntimeError("made to fail")
        return self.blocking.get(line_id, [])

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        return self.keeping.get(line_id, [])

    def delete_line(self, line_id: str) -> None:
        self._delete(line_id)

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return self.blockers(project_id, action)

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        return self.holdings(project_id)

    def delete_project(self, project_id: str) -> None:
        self._delete(project_id)

    def _delete(self, item_id: str) -> None:
        if self.breaks:
            raise RuntimeError("made to fail")
        self.deleted.append(item_id)
        self.keeping.pop(item_id, None)


SAMPLES = Path(__file__).parents[5] / "fixtures" / "compare"


def check_sample(name: str, value: Any) -> None:
    """The tests of the screen use these files. `NX_WRITE_SAMPLES=1` writes them again."""
    assert value["is_sample_data"]
    file = SAMPLES / f"{name}.json"
    if os.environ.get("NX_WRITE_SAMPLES"):
        about = "Made up. Not a result. The engine worked it out from invented models."
        file.parent.mkdir(exist_ok=True)
        text = json.dumps({"about": about, "value": value}, ensure_ascii=False, indent=1)
        file.write_text(text + "\n", encoding="utf-8", newline="\n")
    assert json.loads(file.read_text(encoding="utf-8"))["value"] == value

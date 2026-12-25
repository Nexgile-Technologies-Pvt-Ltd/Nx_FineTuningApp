"""A stand-in for the `projects` module, with made-up data.

Every name and number here is invented. Use it to build and test your module
before the real one is there:

    from nx_engine.fakes.projects import CLAIMS_LINE_ID, FakeProjects

    projects = FakeProjects()
    line = projects.get_line(CLAIMS_LINE_ID)
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime

from nx_engine.contracts.projects import (
    Budget,
    LineArchivedError,
    LineEvent,
    LineNotFoundError,
    LineParticipant,
    LogEntry,
    ModelLine,
    Project,
    ProjectNotFoundError,
    ProjectParticipant,
    Stage,
    StepParticipant,
)

IS_FAKE = True

CLAIMS_PROJECT_ID = "01900000-0000-7000-8000-000000000001"
SERVICE_PROJECT_ID = "01900000-0000-7000-8000-000000000002"

CLAIMS_LINE_ID = "01900000-0000-7000-8000-000000000011"
FRAUD_LINE_ID = "01900000-0000-7000-8000-000000000012"
ARCHIVED_LINE_ID = "01900000-0000-7000-8000-000000000013"
SERVICE_LINE_ID = "01900000-0000-7000-8000-000000000021"

_START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def _projects() -> list[Project]:
    return [
        Project(
            id=CLAIMS_PROJECT_ID,
            name="Sample: Claims",
            business_unit="Sample Insurance",
            owner_name="Sample Owner",
            cost_centre="CC-0000",
            budget=Budget(amount_micros=5_000_000_000, currency="USD"),
            created_at=_START,
            updated_at=_START,
        ),
        Project(
            id=SERVICE_PROJECT_ID,
            name="Sample: Customer service",
            business_unit="Sample Retail",
            owner_name="Sample Owner",
            created_at=_START,
            updated_at=_START,
        ),
    ]


def _lines() -> list[ModelLine]:
    def line(line_id: str, project_id: str, name: str, task: str, stage: Stage) -> ModelLine:
        return ModelLine(
            id=line_id,
            project_id=project_id,
            name=name,
            task_description=task,
            owner_name="Sample Owner",
            stage=stage,
            created_at=_START,
            updated_at=_START,
        )

    return [
        line(
            CLAIMS_LINE_ID,
            CLAIMS_PROJECT_ID,
            "Sample: Claims triage",
            "Sort a claim into one of six queues and say why.",
            Stage.BUILD_DATASET,
        ),
        line(
            FRAUD_LINE_ID,
            CLAIMS_PROJECT_ID,
            "Sample: Fraud flags",
            "Mark claims that need a second look.",
            Stage.CONNECT,
        ),
        replace(
            line(
                ARCHIVED_LINE_ID,
                CLAIMS_PROJECT_ID,
                "Sample: Old letter templates",
                "Choose a letter template.",
                Stage.MONITOR,
            ),
            archived_at=_START,
        ),
        # The same name as a line in the other project. That is allowed.
        line(
            SERVICE_LINE_ID,
            SERVICE_PROJECT_ID,
            "Sample: Claims triage",
            "Sort a customer message into a queue.",
            Stage.EVALUATE,
        ),
    ]


class FakeProjects:
    """Keeps everything in memory. Nothing is saved."""

    is_fake = True

    def __init__(
        self,
        projects: Sequence[Project] | None = None,
        lines: Sequence[ModelLine] | None = None,
    ) -> None:
        self.projects = {p.id: p for p in (_projects() if projects is None else projects)}
        self.lines = {x.id: x for x in (_lines() if lines is None else lines)}
        self.entries: list[LogEntry] = []
        self.participants: dict[str, LineParticipant | ProjectParticipant | StepParticipant] = {}
        self._numbers = itertools.count(1)

    def get(self, project_id: str) -> Project:
        try:
            return self.projects[project_id]
        except KeyError:
            raise ProjectNotFoundError(f"There is no project with the ID {project_id}.") from None

    def get_line(self, line_id: str) -> ModelLine:
        try:
            return self.lines[line_id]
        except KeyError:
            raise LineNotFoundError(f"There is no model line with the ID {line_id}.") from None

    def list_projects(self, *, include_archived: bool = False) -> list[Project]:
        return [
            project
            for project in self.projects.values()
            if include_archived or not project.is_archived
        ]

    def list_lines(self, project_id: str, *, include_archived: bool = False) -> list[ModelLine]:
        self.get(project_id)
        return [
            line
            for line in self.lines.values()
            if line.project_id == project_id and (include_archived or not line.is_archived)
        ]

    def require_writable(self, line_id: str) -> ModelLine:
        line = self.get_line(line_id)
        if line.is_archived:
            raise LineArchivedError(
                f"The model line “{line.name}” is archived, so it is read-only."
            )
        project = self.get(line.project_id)
        if project.is_archived:
            raise LineArchivedError(
                f"The project “{project.name}” is archived, so its model lines are read-only.",
                next_step="Restore the project first, then try again.",
            )
        return line

    def log(self, line_id: str, event: LineEvent) -> LogEntry:
        line = self.get_line(line_id)
        entry = LogEntry(
            id=f"01900000-0000-7000-9000-{next(self._numbers):012d}",
            line_id=line.id,
            project_id=line.project_id,
            event=event,
            at=event.at or datetime.now(UTC),
        )
        self.entries.append(entry)
        return entry

    def register(self, participant: LineParticipant | ProjectParticipant | StepParticipant) -> None:
        self.participants[participant.module] = participant

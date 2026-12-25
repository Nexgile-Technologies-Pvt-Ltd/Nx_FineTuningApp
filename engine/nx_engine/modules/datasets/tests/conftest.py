"""A real `DatasetsService` in an empty workspace, with the stand-ins of the other modules."""

from __future__ import annotations

import pytest
from nx_engine.core import db
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.security import FakeAudit
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.datasets.files import WorkspaceFiles
from nx_engine.modules.datasets.service import DatasetsService
from sqlalchemy import Engine


class World:
    """One service and everything around it."""

    def __init__(self, workspace: db.Database) -> None:
        self.engine: Engine = workspace.engine
        self.session = db.session
        self.audit = FakeAudit()
        self.curation = FakeCuration()
        self.sources = FakeSources()
        self.evaluation = FakeEvaluation()
        self.projects = FakeProjects()
        self.service = DatasetsService(
            session=db.session,
            reading=db.read_session,
            artifacts=WorkspaceFiles(),
            audit=lambda: self.audit,
            curation=lambda: self.curation,
            sources=lambda: self.sources,
            evaluation=lambda: self.evaluation,
            projects=lambda: self.projects,
        )


@pytest.fixture
def world(workspace: db.Database) -> World:
    return World(workspace)

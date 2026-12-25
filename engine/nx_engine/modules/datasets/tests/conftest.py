"""A real `DatasetsService` in an empty workspace, with the stand-ins of the other modules."""

from __future__ import annotations

import pytest
from nx_engine.core import db
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import FakeGates
from nx_engine.fakes.security import FakeAudit
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.datasets.service import DatasetsService
from sqlalchemy import Engine


class World:
    """One service and everything around it."""

    def __init__(self, workspace: db.Database, like: World | None = None) -> None:
        self.workspace = workspace
        self.engine: Engine = workspace.engine
        self.session = db.session
        self.audit = FakeAudit()
        self.curation = FakeCuration()
        self.sources = FakeSources()
        self.evaluation = FakeEvaluation()
        self.projects = FakeProjects()
        self.catalogue = FakeCatalogue()
        self.llm = FakeLlm(self.catalogue)
        self.gates = FakeGates()
        if like is not None:
            # The same surroundings, as after a new start of the app.
            self.curation, self.sources = like.curation, like.sources
            self.catalogue, self.llm = like.catalogue, like.llm
        self.service = DatasetsService(
            session=db.session,
            reading=db.read_session,
            audit=lambda: self.audit,
            curation=lambda: self.curation,
            sources=lambda: self.sources,
            evaluation=lambda: self.evaluation,
            projects=lambda: self.projects,
            catalogue=lambda: self.catalogue,
            llm=lambda: self.llm,
            gates=lambda: self.gates,
        )


@pytest.fixture
def world(workspace: db.Database) -> World:
    return World(workspace)

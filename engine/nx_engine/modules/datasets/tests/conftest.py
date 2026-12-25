"""A real `DatasetsService` in an empty workspace, with the stand-ins of the other modules."""

from __future__ import annotations

import io
from typing import Any

import pytest
from nx_engine.contracts.datasets import Datasets, DatasetVersion
from nx_engine.core import db, jobs, registry
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import FakeGates
from nx_engine.fakes.security import FakeAudit
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.datasets.imports import Import, ImportSettings, WrittenBy
from nx_engine.modules.datasets.service import DatasetsService, LeftOutReason, RowFilter
from nx_engine.modules.datasets.support import SupportSettings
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
        self.compute = FakeCompute()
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
            compute=lambda: self.compute,
        )

    def store(self, data: bytes | str, name: str = "SAMPLE.jsonl") -> str:
        """Keep a file as an upload does, and return its digest."""
        content = data.encode("utf-8") if isinstance(data, str) else data
        return self.service.imports.store(name, io.BytesIO(content)).digest

    def read_file(
        self, version_id: str, data: bytes | str, name: str = "SAMPLE.jsonl", **settings: Any
    ) -> Import:
        """Import a file for real, with a job in a process of its own."""
        said = {"written_by": WrittenBy.PEOPLE, "licence": "Made up for a test"} | settings
        started = self.service.imports.start(
            version_id, self.store(data, name), name, ImportSettings(**said)
        )
        jobs.wait(started.job_id, 60)
        return self.service.imports.get(started.id)

    def freeze(self, version_id: str) -> DatasetVersion:
        """Freeze a draft after its rows were checked with the rules alone.

        A person takes every row back that the rules reject.
        """
        if self.service.support.status(version_id).waiting:
            run = self.service.support.start(version_id, SupportSettings())
            self.service.runs.wait(run.id)
            out = self.service.list_rows(version_id, RowFilter(left_out=True), limit=100)
            rejected = [e.row.row_id for e in out if e.left_out == LeftOutReason.NOT_SUPPORTED]
            if rejected:
                self.service.put_back(version_id, rejected)
        return self.service.freeze(version_id)


@pytest.fixture
def world(workspace: db.Database) -> World:
    world = World(workspace)
    # A job hands its rows to the service that the app knows.
    registry.current().provide(Datasets, world.service)
    return world

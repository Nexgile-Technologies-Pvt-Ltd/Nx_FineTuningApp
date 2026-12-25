"""A real ``RegistryService`` on a real SQLite file, with stand-ins around it."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from contextlib import suppress
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, cast

from nx_engine.contracts.datasets import Party, PartyKind
from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import NewVersion, Registry, SignatureMissingError, Version
from nx_engine.core.artifacts import FileState, FileUse
from nx_engine.core.db import Database
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.distill import FakeDistill
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.fit import FakeFit
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import SAMPLE_LINE_ID, sample_new_version
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.registry.models import Base
from nx_engine.modules.registry.ports import Clock
from nx_engine.modules.registry.service import RegistryService

from .contract_suite import Harness


class MemoryFiles:
    """A file store in memory. Files that nobody stored count as present until ``lose``."""

    def __init__(self) -> None:
        self.content: dict[str, bytes] = {}
        self.lost: set[str] = set()
        self.changed: set[str] = set()
        self.uses: list[tuple[str, str, str, str]] = []
        self.projects: dict[str, str | None] = {}
        """For each file that was stored or used, the project that it belongs to."""

    def exists(self, digest: str, *, project_id: str | None = None) -> bool:
        return digest not in self.lost

    def check(self, digest: str, *, project_id: str | None = None) -> FileState:
        if digest in self.lost:
            return FileState.MISSING
        return FileState.CHANGED if digest in self.changed else FileState.OK

    def open(self, digest: str, *, project_id: str | None = None) -> BinaryIO:
        return BytesIO(self.content[digest])

    def use(
        self,
        digest: str,
        object_type: str,
        object_id: str,
        *,
        label: str,
        file_name: str | None = None,
        project_id: str | None = None,
    ) -> None:
        self.uses.append((digest, object_type, object_id, label))
        self.projects[digest] = project_id

    def release(self, object_type: str, object_id: str) -> None:
        self.uses = [it for it in self.uses if it[1:3] != (object_type, object_id)]

    def users(self, digest: str, *, project_id: str | None = None) -> tuple[FileUse, ...]:
        return tuple(FileUse(*it[1:]) for it in self.uses if it[0] == digest)

    def delete(self, digest: str, *, project_id: str | None = None) -> None:
        assert not self.users(digest), "the real store refuses this"
        self.content.pop(digest, None)
        self.lost.add(digest)

    def put(
        self,
        stream: BinaryIO,
        kind: str,
        *,
        size: int | None = None,
        project_id: str | None = None,
    ) -> str:
        data = stream.read()
        digest = hashlib.sha256(data).hexdigest()
        self.content[digest] = data
        self.projects[digest] = project_id
        return digest


EVERYBODY = Party(kind=PartyKind.ANYONE, name="Everybody, also outside the company")


class World:
    """Everything around the service, so that a test can look at it or break it."""

    def __init__(
        self,
        path: Path,
        *,
        datasets: FakeDatasets | None = None,
        clock: Clock = utc_now,
        is_team: bool = False,
    ) -> None:
        self.database = Database(path)
        self.engine = self.database.engine
        with self.engine.connect().execution_options(nx_write=True) as connection:
            Base.metadata.create_all(connection)
            connection.commit()
        self.projects = FakeProjects()
        self.datasets = datasets or FakeDatasets()
        self.sources = FakeSources()
        self.files = MemoryFiles()
        self.security = FakeSecurity()
        self.events: list[tuple[str, dict[str, object]]] = []
        self.evaluation = FakeEvaluation()
        self.catalogue = FakeCatalogue()
        self.cost = FakeCost()
        self.fit = FakeFit()
        self.distill = FakeDistill()
        self.service = RegistryService(
            session=self.database.session,
            read_session=self.database.read_session,
            projects=self.projects,
            datasets=self.datasets,
            sources=self.sources,
            files=self.files,
            audit=self.security.audit,
            publish=self.publish,
            evaluation=self.evaluation,
            catalogue=self.catalogue,
            cost=self.cost,
            fit=self.fit,
            distill=self.distill,
            retention=self.security.retention,
            secrets=self.security.secrets,
            clock=clock,
            identity=self.security.identity,
            egress=self.security.egress,
            is_team=lambda: is_team,
        )

    def publish(self, topic: str, data: Mapping[str, object]) -> None:
        self.events.append((topic, dict(data)))

    def allow(self, version_id: str) -> None:
        """It passes its tests, and a person releases it."""
        self.evaluation.set_gate(version_id, GateStatus.PASSED)
        gate = self.service.ask_release(version_id)
        self.service.gates.decide(
            gate.id, seen=gate.request.digest, approve=True, reason="Better than the last one."
        )

    def disallow(self, version_id: str) -> None:
        """Its release ends."""
        [decision, *_] = self.service.gates.decisions_about(version_id)
        self.service.gates.end_decision(decision.id, reason="It gave a wrong limit.")

    def damage(self, version_id: str) -> None:
        version = self.service.get(version_id)
        self.files.lost.add(version.files[0].digest)
        self.service.check_files(version_id)

    def add(self, run_id: str = "run-1", line_id: str = SAMPLE_LINE_ID) -> Version:
        return self.register(sample_new_version(run_id, line_id))

    def register(self, new: NewVersion) -> Version:
        """Registered and released, unless it cannot be released before somebody signs it."""
        version = self.service.register(new)
        with suppress(SignatureMissingError):
            self.allow(version.id)
        return version

    def harness(self) -> Harness:
        return Harness(
            registry=cast(Registry, self.service),
            allow=self.allow,
            disallow=self.disallow,
            damage=self.damage,
            open_to=self.open_to,
        )

    def open_to(self, version_id: str, everybody: bool) -> None:
        line_id = self.service.get(version_id).line_id
        self.datasets.callers[line_id] = [EVERYBODY] if everybody else []

"""A real ``RegistryService`` on a real SQLite file, with stand-ins around it."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO, cast

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session

from nx_engine.contracts.registry import NewVersion, Registry, Version
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import SAMPLE_LINE_ID, sample_new_version
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.registry.models import Base, VersionRow
from nx_engine.modules.registry.ports import FileState
from nx_engine.modules.registry.service import RegistryService

from .contract_suite import Harness

NOT_RELEASED = "This version has not passed the promotion gate."


def sqlite_engine(path: Path) -> Engine:
    """Opens SQLite as docs/architecture.md says: WAL, and one writer at a time."""
    engine = create_engine(f"sqlite:///{path}", connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def connect(connection: Any, _: Any) -> None:
        connection.isolation_level = None
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA foreign_keys = ON")

    @event.listens_for(engine, "begin")
    def begin(connection: Any) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


class MemoryFiles:
    """A file store in memory. Files that nobody stored count as present until ``lose``."""

    def __init__(self) -> None:
        self.content: dict[str, bytes] = {}
        self.lost: set[str] = set()
        self.changed: set[str] = set()

    def exists(self, digest: str) -> bool:
        return digest not in self.lost

    def check(self, digest: str) -> FileState:
        if digest in self.lost:
            return FileState.MISSING
        return FileState.CHANGED if digest in self.changed else FileState.OK

    def open(self, digest: str) -> BinaryIO:
        return BytesIO(self.content[digest])

    def put(self, stream: BinaryIO, kind: str) -> str:
        data = stream.read()
        digest = hashlib.sha256(data).hexdigest()
        self.content[digest] = data
        return digest


class World:
    """Everything around the service, so that a test can look at it or break it."""

    def __init__(self, path: Path) -> None:
        self.engine = sqlite_engine(path)
        Base.metadata.create_all(self.engine)
        self.projects = FakeProjects()
        self.files = MemoryFiles()
        self.security = FakeSecurity()
        self.events: list[tuple[str, dict[str, object]]] = []
        self.released: set[str] = set()
        self.service = RegistryService(
            session=self.session,
            projects=self.projects,
            files=self.files,
            audit=self.security.audit,
            publish=self.publish,
            release_check=self.release_check,
            secrets=self.security.secrets,
        )

    @contextmanager
    def session(self) -> Iterator[Session]:
        with Session(self.engine, expire_on_commit=False) as session, session.begin():
            yield session

    def publish(self, topic: str, data: Mapping[str, object]) -> None:
        self.events.append((topic, dict(data)))

    def release_check(self, session: Session, row: VersionRow) -> tuple[str, ...]:
        return () if row.id in self.released else (NOT_RELEASED,)

    def damage(self, version_id: str) -> None:
        version = self.service.get(version_id)
        self.files.lost.add(version.files[0].digest)
        self.service.check_files(version_id)

    def add(self, run_id: str = "run-1", line_id: str = SAMPLE_LINE_ID) -> Version:
        return self.register(sample_new_version(run_id, line_id))

    def register(self, new: NewVersion) -> Version:
        version = self.service.register(new)
        self.released.add(version.id)
        return version

    def harness(self) -> Harness:
        return Harness(
            registry=cast(Registry, self.service),
            allow=self.released.add,
            disallow=self.released.discard,
            damage=self.damage,
        )

"""A real `DatasetsService` on a SQLite file, with the fakes of the other modules."""

from __future__ import annotations

import hashlib
import io
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session

from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.security import FakeAudit
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.datasets.models import Base, trigger_statements
from nx_engine.modules.datasets.service import DatasetsService, SessionFactory


class MemoryArtifacts:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def put(self, stream: BinaryIO, kind: str) -> str:
        data = stream.read()
        digest = hashlib.sha256(data).hexdigest()
        self.files[digest] = data
        return digest

    def open(self, digest: str) -> BinaryIO:
        return io.BytesIO(self.files[digest])


def sqlite_engine(path: Path) -> Engine:
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def _settings(connection: Any, _record: object) -> None:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")

    return engine


def prepare(engine: Engine) -> None:
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        for statement in trigger_statements(engine.dialect.name):
            connection.execute(text(statement))


def sessions(engine: Engine) -> SessionFactory:
    @contextmanager
    def open_session() -> Iterator[Session]:
        with Session(engine) as session, session.begin():
            yield session

    return open_session


class World:
    """One service and everything around it."""

    def __init__(self, engine: Engine) -> None:
        prepare(engine)
        self.engine = engine
        self.session = sessions(engine)
        self.audit = FakeAudit()
        self.artifacts = MemoryArtifacts()
        self.curation = FakeCuration()
        self.sources = FakeSources()
        self.service = DatasetsService(
            session=self.session,
            audit=self.audit,
            artifacts=self.artifacts,
            curation=self.curation,
            sources=self.sources,
        )


@pytest.fixture
def make_world(tmp_path: Path) -> Iterator[Callable[[], World]]:
    engines: list[Engine] = []

    def make() -> World:
        engine = sqlite_engine(tmp_path / f"Prüfung {len(engines)}.db")
        engines.append(engine)
        return World(engine)

    yield make
    for engine in engines:
        engine.dispose()


@pytest.fixture
def world(make_world: Callable[[], World]) -> World:
    return make_world()

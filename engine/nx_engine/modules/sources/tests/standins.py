"""Small stand-ins for the core, for tests only."""

from __future__ import annotations

import hashlib
import io
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, BinaryIO

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.sources.models import Base, SourceRow
from nx_engine.modules.sources.ports import OpenSession, Ports


class MemoryArtifacts:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.puts = 0

    def put(self, stream: BinaryIO, kind: str) -> str:
        data = stream.read()
        digest = hashlib.sha256(data).hexdigest()
        self.files[digest] = data
        self.puts += 1
        return digest

    @contextmanager
    def open(self, digest: str) -> Iterator[BinaryIO]:
        yield io.BytesIO(self.files[digest])


@dataclass
class RecordedEvents:
    published: list[tuple[str, Mapping[str, object]]] = field(default_factory=list)

    def publish(self, topic: str, data: Mapping[str, object]) -> None:
        self.published.append((topic, data))

    def kinds(self) -> list[object]:
        return [data["kind"] for _, data in self.published if "kind" in data]


class FakeClock:
    """Moves on by itself, a little with each look."""

    def __init__(self) -> None:
        self.time = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.time += timedelta(milliseconds=1)
        return self.time


class World:
    """Everything a test needs, and a look inside."""

    def __init__(self) -> None:
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(engine)

        @contextmanager
        def open_session() -> Iterator[Session]:
            with Session(engine, expire_on_commit=False) as session, session.begin():
                yield session

        self.open_session: OpenSession = open_session
        self.artifacts = MemoryArtifacts()
        self.events = RecordedEvents()
        self.security = FakeSecurity()
        self.clock = FakeClock()
        self.ports = Ports(open_session, self.artifacts, self.events, self.security, self.clock)

    def add_source(self, kind: str = "local_folder", **values: Any) -> SourceRow:
        row = SourceRow(
            project_id=values.pop("project_id", "project-1"),
            name=values.pop("name", "Made-up source"),
            kind=kind,
            settings=values.pop("settings", {}),
            rules=values.pop("rules", {}),
            created_at=self.clock(),
            updated_at=self.clock(),
            **values,
        )
        with self.open_session() as session:
            session.add(row)
        return row

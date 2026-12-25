"""What this module needs from the core, in the smallest form.

The names follow ``docs/architecture.md``. ``wiring.py`` connects them to the real
core, and the tests use stand-ins, so nothing else here knows where they come from.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import BinaryIO, Protocol

from sqlalchemy.orm import Session

from nx_engine.contracts.security import Security

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""As in ``core.db``: ``session()`` commits at the end of the block or rolls back on an
error, and only one can be open at a time. ``read_session()`` only reads."""


class Artifacts(Protocol):
    def put(self, stream: BinaryIO, kind: str) -> str:
        """Stores the content once and returns its SHA-256 digest."""
        ...

    def open(self, digest: str) -> AbstractContextManager[BinaryIO]: ...


class Events(Protocol):
    def publish(self, topic: str, data: Mapping[str, object]) -> None: ...


class Jobs(Protocol):
    def submit(self, kind: str, payload: Mapping[str, object], project_id: str) -> str:
        """Starts slow work and returns the ID of the job."""
        ...


@dataclass(frozen=True)
class Ports:
    session: OpenSession
    read_session: OpenSession
    artifacts: Artifacts
    events: Events
    security: Security
    jobs: Jobs
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


ARTIFACT_DOCUMENT = "document"
ARTIFACT_TEXT = "document_text"
ARTIFACT_PAGE_IMAGE = "document_page_image"

JOB_SYNC = "sources.sync"
JOB_READ = "sources.read"

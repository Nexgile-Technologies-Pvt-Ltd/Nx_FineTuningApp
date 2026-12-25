"""What this module needs from the core, in the smallest form.

The names follow ``docs/architecture.md``. ``wiring.py`` connects them to the real
core, and the tests use stand-ins, so nothing else here knows where they come from.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import BinaryIO, Protocol

from sqlalchemy.orm import Session

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Gates
from nx_engine.contracts.security import Directory, Security

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""As in ``core.db``: ``session()`` commits at the end of the block or rolls back on an
error, and only one can be open at a time. ``read_session()`` only reads."""


class Artifacts(Protocol):
    def working_for(self, project_id: str | None) -> AbstractContextManager[None]:
        """Inside, a file belongs to this project. A team server keeps the files of each project
        apart, with a key of their own (NFR-4)."""
        ...

    def put(self, stream: BinaryIO, kind: str) -> str:
        """Stores the content once and returns its SHA-256 digest."""
        ...

    def open(self, digest: str) -> AbstractContextManager[BinaryIO]: ...

    def use(
        self,
        digest: str,
        object_type: str,
        object_id: str,
        *,
        label: str,
        file_name: str | None = None,
    ) -> None:
        """Keeps the file for as long as the object needs it. Files without a use go away."""
        ...

    def release(self, object_type: str, object_id: str) -> None: ...

    def delete_unused(self, digest: str) -> None:
        """Deletes the file at once, unless something still uses it."""
        ...


class Events(Protocol):
    def publish(self, topic: str, data: Mapping[str, object]) -> None: ...


class JobNow(StrEnum):
    """A job that has not ended."""

    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"


class Jobs(Protocol):
    def submit(
        self,
        kind: str,
        payload: Mapping[str, object],
        project_id: str,
        *,
        title: str,
        screen_path: str,
    ) -> str:
        """Starts slow work and returns the ID of the job."""
        ...

    def state(self, job_id: str) -> JobNow | None:
        """``None`` when the job has ended, or was never there."""
        ...

    def cancel(self, job_id: str) -> None:
        """Ends the job. Does nothing when it has already ended."""
        ...


@dataclass(frozen=True)
class Ports:
    session: OpenSession
    read_session: OpenSession
    artifacts: Artifacts
    events: Events
    security: Security
    jobs: Jobs
    gates: Callable[[], Gates]
    projects: Callable[[], Projects]
    """Asked for when they are needed, because both can start after this module."""
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    directory: Callable[[], Directory | None] = lambda: None
    """The people and groups of the company. ``None`` when nobody can be asked."""
    is_server: bool = False
    """Whether this is a team server, and not the desktop app."""


ARTIFACT_DOCUMENT = "documents"
ARTIFACT_TEXT = "document_text"
ARTIFACT_PAGE_IMAGE = "document_page_image"
ARTIFACT_LISTING = "source_listings"

USE_PREVIEW = "sources.preview"
USE_VERSION = "sources.version"
"""A version of a document uses its file, and its text when a person corrected it."""
USE_READING = "sources.reading"
"""What a parser made of a file uses the text and the pictures in it."""

JOB_SYNC = "sources.sync"
JOB_READ = "sources.read"
JOB_PREVIEW = "sources.preview"
JOB_COMPARE = "sources.compare"

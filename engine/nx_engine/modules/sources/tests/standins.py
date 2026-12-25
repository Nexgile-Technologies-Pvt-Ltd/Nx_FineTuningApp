"""Small stand-ins for the core, for tests only."""

from __future__ import annotations

import hashlib
import io
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from nx_engine.contracts.security import Directory
from nx_engine.contracts.sources import Box, PageMethod, PassageKind
from nx_engine.core.db import Database
from nx_engine.core.modules import all_modules
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import FakeGates
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.sources.extraction import Extractor
from nx_engine.modules.sources.filetypes import PDF, decode_text
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.parsers import ParseFailedError, ReadSettings
from nx_engine.modules.sources.ports import JOB_PREVIEW, JOB_READ, JOB_SYNC, JobNow, Ports
from nx_engine.modules.sources.problems import damaged
from nx_engine.modules.sources.reading import (
    PartDraft,
    PassageDraft,
    Reading,
    ReadPage,
    assemble,
)
from nx_engine.modules.sources.service import SourcesService


class MemoryArtifacts:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.uses: dict[tuple[str, str], set[str]] = {}
        self.puts = 0
        self.project_id: str | None = None
        self.projects: dict[str, set[str | None]] = {}
        """For which projects each file was stored."""

    @contextmanager
    def working_for(self, project_id: str | None) -> Iterator[None]:
        before, self.project_id = self.project_id, project_id
        yield
        self.project_id = before

    def put(self, stream: BinaryIO, kind: str) -> str:
        data = stream.read()
        digest = hashlib.sha256(data).hexdigest()
        self.files[digest] = data
        self.projects.setdefault(digest, set()).add(self.project_id)
        self.puts += 1
        return digest

    @contextmanager
    def open(self, digest: str) -> Iterator[BinaryIO]:
        yield io.BytesIO(self.files[digest])

    def use(
        self,
        digest: str,
        object_type: str,
        object_id: str,
        *,
        label: str,
        file_name: str | None = None,
    ) -> None:
        assert digest in self.files
        self.uses.setdefault((object_type, object_id), set()).add(digest)

    def release(self, object_type: str, object_id: str) -> None:
        self.uses.pop((object_type, object_id), None)

    def delete_unused(self, digest: str) -> None:
        if digest in self.unused():
            del self.files[digest]

    def unused(self) -> set[str]:
        return set(self.files) - set().union(*self.uses.values())


@dataclass
class RecordedEvents:
    published: list[tuple[str, Mapping[str, object]]] = field(default_factory=list)

    def publish(self, topic: str, data: Mapping[str, object]) -> None:
        self.published.append((topic, data))

    def kinds(self) -> list[object]:
        return [data["kind"] for _, data in self.published if "kind" in data]


class RecordedJobs:
    """Keeps the jobs. ``World.work`` runs them."""

    def __init__(self) -> None:
        self.waiting: list[tuple[str, dict[str, object]]] = []
        self.count = 0
        self.active: set[str] = set()
        self.cancelled: list[str] = []

    def submit(
        self,
        kind: str,
        payload: Mapping[str, object],
        project_id: str,
        *,
        title: str,
        screen_path: str,
    ) -> str:
        assert title and screen_path.startswith("/")
        self.waiting.append((kind, dict(payload)))
        self.count += 1
        job_id = f"job-{self.count}"
        self.active.add(job_id)
        return job_id

    def state(self, job_id: str) -> JobNow | None:
        return JobNow.QUEUED if job_id in self.active else None

    def cancel(self, job_id: str) -> None:
        self.active.discard(job_id)
        self.cancelled.append(job_id)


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
        self._folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.database = Database(Path(self._folder.name) / "workspace.db")
        self.database.migrate([module for module in all_modules() if module.name == "sources"])
        self.session = self.database.session
        self.artifacts = MemoryArtifacts()
        self.events = RecordedEvents()
        self.security = FakeSecurity()
        self.clock = FakeClock()
        self.jobs = RecordedJobs()
        self.gates = FakeGates()
        self.projects = FakeProjects()
        self.directory: Directory | None = None
        self.ports = Ports(
            self.database.session,
            self.database.read_session,
            self.artifacts,
            self.events,
            self.security,
            self.jobs,
            lambda: self.gates,
            lambda: self.projects,
            self.clock,
            lambda: self.directory,
        )

        self.parser = LineParser()
        self.service = SourcesService(self.ports)

    def work(self) -> list[str]:
        """Runs every waiting job, and those that they start. Returns their results."""
        results = []
        while self.jobs.waiting:
            kind, payload = self.jobs.waiting.pop(0)
            if kind == JOB_SYNC:
                results.append(self.service.run_sync(payload))
            elif kind == JOB_PREVIEW:
                self.service.run_preview(payload)
            elif kind == JOB_READ:
                source_id = payload.get("source_id")
                Extractor(self.ports, self.parser).run(
                    str(payload["project_id"]), str(source_id) if source_id else None
                )
            else:
                raise AssertionError(f"no handler for {kind}")
        self.jobs.active.clear()
        return results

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
        with self.session() as session:
            session.add(row)
        return row


class LineParser:
    """Reads plain text only: one line is one passage, and a form feed starts a page.

    A first line such as ``confidence 0.4`` sets the confidence of the whole file, and
    ``confidence none`` leaves it out.
    """

    def __init__(self) -> None:
        self.calls = 0

    def name(self, media_type: str, settings: ReadSettings) -> str:
        return "line parser 1"

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        self.calls += 1
        file.seek(0)
        text = decode_text(file.read())
        confidence: float | None = 1.0
        if text.startswith("confidence "):
            first, _, text = text.partition("\n")
            value = first.removeprefix("confidence ")
            confidence = None if value == "none" else float(value)
        if text.startswith("broken"):
            raise ParseFailedError(damaged())
        drafts, pages = [], []
        if media_type == PDF:
            text = "Made-up text of a PDF."
        for number, page in enumerate(text.split("\f"), start=1):
            pages.append(ReadPage(number, 595, 842, PageMethod.TEXT_LAYER, confidence))
            for at, line in enumerate(page.splitlines()):
                heading = line.startswith("# ")
                box = Box(0.1, at / 100, 0.9, (at + 1) / 100) if media_type == PDF else None
                drafts.append(
                    PassageDraft(
                        PassageKind.HEADING if heading else PassageKind.PARAGRAPH,
                        [PartDraft(number, box, line.lstrip("# "))],
                        level=1 if heading else None,
                    )
                )
        return assemble(drafts, pages, parser="line parser 1", digest=digest)

"""Small stand-ins for the rest of the app, for tests only. ALL DATA IS MADE UP."""

from __future__ import annotations

import os
import re
import tempfile
import time
import weakref
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import sqlalchemy as sa

from nx_engine.contracts.router import Agent
from nx_engine.contracts.traces import TracesError
from nx_engine.core.db import Database
from nx_engine.core.modules import all_modules
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import FakeGates, FakeRegistry
from nx_engine.fakes.router import FakeRouter
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.traces.capture import CaptureChoice
from nx_engine.modules.traces.imports.work import ImportState
from nx_engine.modules.traces.ports import JOB_IMPORT, Cleaned, Ports
from nx_engine.modules.traces.service import TracesService
from nx_engine.modules.traces.tests.contract_checks import AGENT, OPEN_AGENT, PROJECT, START
from nx_engine.modules.traces.work import TraceWorkState
from nx_engine.testing import new_postgres

_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d ]{7,}\d")
_NAME = re.compile(r"Marker Person|Mara Beispiel")


@dataclass
class SimpleCleaner:
    """Knows e-mail addresses, numbers of telephones and two names."""

    trouble: str | None = None
    fails_for: str | None = None
    """Raises when this is in a text. Empty: always. Its words quote the text on purpose."""
    hold_for: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    allows: bool = False
    seen: list[str] = field(default_factory=list)

    def problem(self) -> str | None:
        return self.trouble

    def clean(self, project_id: str, texts: Sequence[str]) -> Cleaned:
        self.seen += texts
        whole = "".join(texts)
        if self.fails_for is not None and self.fails_for in whole:
            raise ValueError(f"cannot read {whole}")
        counts = {"email": 0, "phone": 0, "person": 0}
        cleaned = []
        for text in texts:
            for kind, pattern in (("email", _MAIL), ("phone", _PHONE), ("person", _NAME)):
                text, found = pattern.subn(f"[{kind.upper()}]", text)
                counts[kind] += found
            cleaned.append(text)
        return Cleaned(
            tuple(cleaned),
            {kind: count for kind, count in counts.items() if count},
            self.hold_for,
            self.languages,
            self.allows,
            "rules-1",
        )


class RecordedJobs:
    """Keeps the jobs. ``World.work`` runs them."""

    def __init__(self) -> None:
        self.waiting: dict[str, tuple[str, dict[str, object]]] = {}
        self.titles: list[str] = []

    def submit(
        self,
        kind: str,
        payload: Mapping[str, object],
        project_id: str,
        *,
        title: str,
        screen_path: str,
    ) -> str:
        assert screen_path.startswith("/")
        self.titles.append(title)
        job_id = f"job-{len(self.titles)}"
        self.waiting[job_id] = (kind, dict(payload))
        return job_id

    def is_active(self, job_id: str) -> bool:
        return job_id in self.waiting

    def cancel(self, job_id: str) -> None:
        self.waiting.pop(job_id, None)


class World:
    """The real module with a database of its own, and stand-ins around it."""

    def __init__(self, folder: Path | None = None) -> None:
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.folder = folder or Path(self._temporary.name)
        self.database = Database(self._postgres() or self.folder / "workspace.db")
        self.database.migrate([module for module in all_modules() if module.name == "traces"])
        self.security = FakeSecurity()
        self.projects = FakeProjects()
        self.router = FakeRouter()
        self.versions = FakeRegistry()
        self.datasets = FakeDatasets()
        self.catalogue = FakeCatalogue()
        self.llm = FakeLlm(self.catalogue)
        self.gates = FakeGates()
        self.cleaner = SimpleCleaner()
        self.jobs = RecordedJobs()
        self.time = START + timedelta(minutes=5)
        self.published: list[tuple[str, Mapping[str, object]]] = []
        self.ports = Ports(
            session=self.database.session,
            read_session=self.database.read_session,
            publish=lambda topic, data: self.published.append((topic, data)),
            security=self.security,
            projects=lambda: self.projects,
            router=lambda: self.router,
            versions=lambda: self.versions,
            datasets=lambda: self.datasets,
            catalogue=lambda: self.catalogue,
            llm=lambda: self.llm,
            gates=lambda: self.gates,
            cleaner=self.cleaner,
            jobs=self.jobs,
            now=lambda: self.time,
        )
        self.traces = TracesService(self.ports)

    def _postgres(self) -> sa.URL | None:
        """A database of its own on PostgreSQL, when `NX_TEST_DATABASE` asks for it."""
        if os.environ.get("NX_TEST_DATABASE") != "postgres":
            return None
        open_ones = ExitStack()
        weakref.finalize(self, open_ones.close)
        return sa.make_url(open_ones.enter_context(new_postgres()))

    def written(self) -> bytes:
        """Every table and every file. The database is closed after that."""
        with self.database.read_session() as session:
            tables = sa.inspect(session.connection()).get_table_names()
            rows = [
                repr(tuple(row))
                for name in tables
                for row in session.execute(sa.select(sa.text("*")).select_from(sa.table(name)))
            ]
        self.database.close()
        files = [path.read_bytes() for path in self.folder.rglob("*") if path.is_file()]
        return "\n".join(rows).encode() + b"".join(files)

    def add_agent(self, agent_id: str, project_id: str = PROJECT) -> None:
        known = self.router.list_agents()[0]
        self.router.agents[agent_id] = replace(
            known, id=agent_id, name=f"Agent {agent_id}", project_id=project_id
        )

    def switch_on(self, agent_id: str, **choice: object) -> None:
        self.traces.change_capture(agent_id, CaptureChoice(is_on=True, **choice))  # type: ignore[arg-type]

    @classmethod
    def with_agents(cls, folder: Path | None = None) -> World:
        world = cls(folder)
        world.add_agent(AGENT)
        world.add_agent(OPEN_AGENT)
        world.switch_on(AGENT)
        world.switch_on(OPEN_AGENT, needs_yes=False, reason="A test team that agreed. Made up.")
        return world

    def work(self) -> None:
        """Runs every job to its end, as ``tasks.py`` does."""
        for job_id, (kind, payload) in list(self.jobs.waiting.items()):
            if kind != JOB_IMPORT:
                self.follow(kind, str(payload["work_id"]))
                del self.jobs.waiting[job_id]
                continue
            import_id = str(payload["import_id"])
            try:
                while not self.traces.imports.step(import_id)[1]:
                    pass
            except TracesError as error:
                self.traces.imports.end(import_id, ImportState.FAILED, error.detail)
            else:
                self.traces.imports.end(import_id, ImportState.DONE)
            del self.jobs.waiting[job_id]

    def follow(self, kind: str, work_id: str) -> None:
        """One run of the job, up to its end."""
        work = self.traces.works[kind]
        work.begin(work_id)
        try:
            while not work.how_far(work_id).is_over:
                time.sleep(0.005)
        except TracesError as error:
            work.end(work_id, TraceWorkState.FAILED, error.detail, error.next_step)
        else:
            work.end(work_id, TraceWorkState.DONE)

    def actions(self) -> list[str]:
        return self.security.audit.actions()


__all__ = ["UTC", "Agent", "SimpleCleaner", "World", "datetime"]

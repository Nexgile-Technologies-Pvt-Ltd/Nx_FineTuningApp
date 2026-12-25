"""Small stand-ins for the rest of the app, for tests only. ALL DATA IS MADE UP."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nx_engine.contracts.router import Agent
from nx_engine.core.db import Database
from nx_engine.core.modules import all_modules
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.router import FakeRouter
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.traces.capture import CaptureChoice
from nx_engine.modules.traces.ports import Cleaned, Ports
from nx_engine.modules.traces.service import TracesService
from nx_engine.modules.traces.tests.contract_checks import AGENT, OPEN_AGENT, PROJECT, START

_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d ]{7,}\d")
_NAME = re.compile(r"Marker Person")


@dataclass
class SimpleCleaner:
    """Knows e-mail addresses, numbers of telephones and one name."""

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


class World:
    """The real module with a database of its own, and stand-ins around it."""

    def __init__(self, folder: Path | None = None) -> None:
        self._temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.folder = folder or Path(self._temporary.name)
        self.database = Database(self.folder / "workspace.db")
        self.database.migrate([module for module in all_modules() if module.name == "traces"])
        self.security = FakeSecurity()
        self.projects = FakeProjects()
        self.router = FakeRouter()
        self.cleaner = SimpleCleaner()
        self.time = START + timedelta(minutes=5)
        self.published: list[tuple[str, Mapping[str, object]]] = []
        self.ports = Ports(
            session=self.database.session,
            read_session=self.database.read_session,
            publish=lambda topic, data: self.published.append((topic, data)),
            security=self.security,
            projects=lambda: self.projects,
            router=lambda: self.router,
            cleaner=self.cleaner,
            now=lambda: self.time,
        )
        self.traces = TracesService(self.ports)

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

    def actions(self) -> list[str]:
        return self.security.audit.actions()


__all__ = ["UTC", "Agent", "SimpleCleaner", "World", "datetime"]

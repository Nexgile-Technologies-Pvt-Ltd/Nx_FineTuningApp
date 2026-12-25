"""The router with stand-ins for all other modules. Every name and number is made up."""

from __future__ import annotations

import socket
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import make_url

from nx_engine.contracts.router import ModelKind, TargetSpec
from nx_engine.contracts.security import EgressPurpose
from nx_engine.core import db, events
from nx_engine.core.db import Database
from nx_engine.core.modules import all_modules
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, FakeCatalogue
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.pricing import FakePricing
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import FakeGates, FakeRegistry
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.serving import FakeServing
from nx_engine.fakes.traces import FakeTraces
from nx_engine.modules.router.agents import AgentValues
from nx_engine.modules.router.models import Base
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.service import RouterService


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def until[T](check: Callable[[], T], seconds: float = 20) -> T:
    """Wait for something that happens in another process."""
    end = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.02)
    return found


def open_database(place: Path | str) -> Database:
    """With the tables of the router. Costs nothing when they are there."""
    database = Database(place if isinstance(place, Path) else make_url(place))
    database.migrate(m for m in all_modules() if m.name == "router")
    return database


class World:
    def __init__(self, folder: Path, server: str | None = None) -> None:
        """With ``server``, the address of a PostgreSQL database, it plays a team server."""
        self.folder = folder
        self.database = open_database(server or folder / "workspace.db")
        db.use(self.database)
        self.projects = FakeProjects()
        self.serving = FakeServing()
        self.registry = FakeRegistry()
        self.gates = FakeGates()
        self.catalogue = FakeCatalogue()
        self.pricing = FakePricing()
        self.evaluation = FakeEvaluation()
        self.datasets = FakeDatasets()
        self.cost = FakeCost(self.pricing, now=lambda: self.now or utc_now())
        self.security = FakeSecurity()
        self.traces = FakeTraces((), rules=(), left_out={})
        # The stand-in never connects. The gateway is our own process on this computer.
        self.security.egress.client = own_process_client  # type: ignore[method-assign]
        self.published: list[str] = []
        self.listeners: dict[str, events.Listener] = {}
        """Who listens to a topic. A test plays the other module."""
        self.events: list[Mapping[str, object]] = []
        """What each of the published topics said."""
        self.now: datetime | None = None
        """Set it to stop the clock of the router."""
        self.router = self.service()

    def service(self) -> RouterService:
        """A second one plays the engine after a restart."""
        return RouterService(
            Parts(
                session=self.database.session,
                read_session=self.database.read_session,
                projects=self.projects,
                serving=self.serving,
                registry=self.registry,
                gates=self.gates,
                catalogue=self.catalogue,
                pricing=self.pricing,
                evaluation=self.evaluation,
                datasets=self.datasets,
                cost=self.cost,
                security=self.security,
                traces=self.traces,
                publish=self._publish,
                folder=lambda: self.folder / "gateway",
                clock=lambda: self.now or utc_now(),
                listen=self._listen,
            )
        )

    def _listen(self, topics: Sequence[str], listener: events.Listener) -> Callable[[], None]:
        self.listeners |= dict.fromkeys(topics, listener)

        def stop() -> None:
            for topic in topics:
                self.listeners.pop(topic, None)

        return stop

    def _publish(self, topic: str, data: Mapping[str, object]) -> None:
        self.published.append(topic)
        self.events.append(data)

    def close(self) -> None:
        self.router.stop()
        db.use(None)
        self.database.close()

    def stored(self) -> str:
        """Everything that is in the database, as text."""
        with self.database.read_session() as session:
            tables = [
                session.execute(table.select()).all() for table in Base.metadata.sorted_tables
            ]
        written = [file.read_bytes() for file in self.folder.glob("workspace.db*")]
        return repr(tables) + b"".join(written).decode("utf-8", errors="replace")

    # Sample data

    def add_model(self, base_url: str = "https://models.example/v1", **values: Any) -> str:
        host = httpx.URL(base_url)
        self.security.egress.allow(
            host.host, host.port or 443, EgressPurpose.MODEL_CALL, internal=True
        )
        fields: dict[str, Any] = {
            "name": "Sample: A model",
            "kind": ModelKind.OPEN,
            "model_id": OPEN_STUDENT_ID,
            "base_url": base_url,
            "upstream_model": "sample-upstream",
            "region": "eu",
        }
        return self.router.register_target(TargetSpec(**(fields | values))).id

    def add_agent(self, model: str | None, project_id: str = "", **values: Any) -> str:
        project_id = project_id or next(iter(self.projects.projects))
        fields: dict[str, Any] = {"name": "Sample: Claims agent", "model": model}
        return self.router.add_agent(project_id, AgentValues(**(fields | values))).id


def own_process_client(purpose: EgressPurpose, **options: Any) -> httpx.Client:
    assert purpose is EgressPurpose.LOCAL_PROCESS
    return httpx.Client(trust_env=False, **options)

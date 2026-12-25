"""A made-up company whose documents are at a remote source, for the tests of such sources."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from nx_engine.contracts.sources import DocumentFilter, DocumentState
from nx_engine.modules.sources.connect import addresses
from nx_engine.modules.sources.connectors import base
from nx_engine.modules.sources.models import SourceRow, SyncRow
from nx_engine.modules.sources.tests.standins import World


@dataclass
class Company:
    world: World = field(default_factory=World)
    waits: list[float] = field(default_factory=list)

    def connect_to(
        self,
        answer: Callable[[httpx.Request], httpx.Response],
        kind: str,
        settings: dict[str, Any],
        secrets: dict[str, str],
        name: str = "Claims",
    ) -> SourceRow:
        self.world.security.egress.respond = answer
        names = [address.name for address in addresses(kind, settings)]
        return self.world.service.create_source(
            "project-1", name, kind, settings, secrets=secrets, allow_addresses=names
        )

    def sync(self, source: SourceRow) -> SyncRow:
        self.world.gates.approve_all()
        service = self.world.service
        try:
            service.start_sync(source.id)
        except Exception:
            self.world.gates.approve_all()
            service.start_sync(source.id)
        waiting, self.world.jobs.waiting = self.world.jobs.waiting[:1], []
        sync_id = service.run_sync(waiting[0][1])
        self.world.jobs.waiting.clear()
        self.world.jobs.active.clear()
        return service.get_sync(sync_id)

    def paths(self, *states: DocumentState) -> list[str]:
        wanted = DocumentFilter(states=states)
        found: list[str] = []
        cursor = None
        while True:
            page = self.world.service.list_documents(wanted, cursor=cursor, limit=200)
            found += [document.path for document in page.items]
            cursor = page.next_cursor
            if cursor is None:
                return sorted(found)

    def document(self, path: str) -> Any:
        everything = self.world.service.list_documents(DocumentFilter(states=()), limit=200).items
        found = {document.path: document for document in everything}
        assert path in found, sorted(found)
        return found[path]

    def skipped(self, sync: SyncRow) -> dict[str, str]:
        """Why, by the path of each file that the report names as skipped."""
        entries = self.world.service.list_sync_entries(sync.id, kind="skipped", limit=200).items
        return {entry.path: str(entry.message) for entry in entries}


def note_waits(company: Company, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody waits in a test. The seconds go to ``company.waits``."""
    real = base.Access

    def access(*args: Any, **values: Any) -> base.Access:
        return real(*args, **{**values, "sleep": company.waits.append})

    monkeypatch.setattr("nx_engine.modules.sources.connections.Access", access)

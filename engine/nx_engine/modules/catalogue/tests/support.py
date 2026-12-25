"""A real `CatalogueService` on a real SQLite file, with stand-ins around it."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, BinaryIO

from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.registry import SAMPLE_PROJECT_ID, FakeRegistry
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.catalogue.approvals import NewApproval, confirmation_statement
from nx_engine.modules.catalogue.records import Approval, Scope
from nx_engine.modules.catalogue.service import CatalogueService

OPEN = "granite-4.2-30b"
SMALL = "granite-4.2-3b"
CLAUDE = "claude-opus-5-6"
MISTRAL_MEDIUM = "mistral-medium-3.5"

__all__ = ["CLAUDE", "MISTRAL_MEDIUM", "OPEN", "SAMPLE_PROJECT_ID", "SMALL", "World"]


class MemoryDocuments:
    def __init__(self) -> None:
        self.content: dict[str, bytes] = {}
        self.kept: dict[str, str] = {}
        self.places: dict[str, str | None] = {}

    def put(self, stream: BinaryIO, kind: str, project_id: str | None) -> str:
        data = stream.read()
        digest = hashlib.sha256(data).hexdigest()
        self.content[digest] = data
        return digest

    def keep(
        self, digest: str, approval_id: str, label: str, file_name: str, project_id: str | None
    ) -> None:
        self.kept[approval_id] = digest
        self.places[approval_id] = project_id


class World:
    """Needs the `workspace` fixture, which opens the database."""

    def __init__(self, security: Any = None) -> None:
        self.now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
        self.projects = FakeProjects()
        self.registry = FakeRegistry(samples=False)
        self.security = security or FakeSecurity()
        self.documents = MemoryDocuments()
        self.catalogue = self.open()

    def open(self) -> CatalogueService:
        """The service as a fresh start of the app makes it."""
        return CatalogueService(
            security=self.security,
            projects=self.projects,
            documents=self.documents,
            versions=self.registry,
            clock=lambda: self.now,
        )

    @property
    def line_ids(self) -> list[str]:
        return list(self.projects.lines)

    def new_approval(
        self,
        model_id: str = CLAUDE,
        *,
        scope: Scope | None = None,
        days: int = 30,
        document: bytes = b"Sample approval. This text is made up.",
        starts_on: date | None = None,
    ) -> NewApproval:
        today = self.now.date()
        return NewApproval(
            model_id=model_id,
            scope=scope or Scope.workspace(),
            document_name="sample-approval.pdf",
            document=document,
            approved_by="Sample Counsel",
            confirmed_by="Sample Admin",
            starts_on=starts_on or today,
            ends_on=today + timedelta(days=days),
        )

    def approve(self, model_id: str = CLAUDE, **options: Any) -> Approval:
        new = self.new_approval(model_id, **options)
        statement = confirmation_statement(self.catalogue.get_model(model_id), new)
        return self.catalogue.approvals.attach(replace(new, confirmed_statement=statement))

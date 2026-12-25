"""A workspace with made-up documents, for the tests of storage and routes."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest

from nx_engine.contracts.curation import Curation
from nx_engine.contracts.security import AuditEntry, AuditFilter, Security
from nx_engine.contracts.sources import Document, Sources
from nx_engine.core import db, registry
from nx_engine.fakes.sources import SAMPLE_PROJECT_ID, FakeSources, Line
from nx_engine.modules.curation.service import CurationService

PROJECT = SAMPLE_PROJECT_ID


def logged() -> list[AuditEntry]:
    """The activity log, newest first. It works with the real module and its stand-in."""
    return list(registry.get(Security).audit.search(AuditFilter(), limit=200).entries)


type AddDocument = Callable[..., Document]


@pytest.fixture
def sources(workspace: db.Database) -> FakeSources:
    """An empty stand-in for `sources`."""
    made_up = FakeSources(samples=False)
    registry.current().provide(Sources, made_up)
    return made_up


@pytest.fixture
def add(sources: FakeSources) -> AddDocument:
    """`add("name.pdf", "First paragraph", "Second")` adds a made-up document."""

    def _add(
        name: str, *paragraphs: str | Line, document_id: str | None = None, language: str = "en"
    ) -> Document:
        lines = [Line(part) if isinstance(part, str) else part for part in paragraphs]
        return sources.add(name, lines, document_id=document_id, languages=(language,))

    return _add


@pytest.fixture
def service(sources: FakeSources) -> CurationService:
    return cast(CurationService, registry.get(Curation))

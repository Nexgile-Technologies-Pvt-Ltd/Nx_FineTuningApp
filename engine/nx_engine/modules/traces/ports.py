"""What this module needs from the rest of the app, in the smallest form."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Gates, Registry
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import Security

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""As in ``core.db``: ``session()`` commits at the end of the block or rolls back on an
error, and only one can be open at a time. ``read_session()`` only reads."""

type Publish = Callable[[str, Mapping[str, object]], None]


@dataclass(frozen=True, slots=True)
class Cleaned:
    """Texts without the personal data and secrets that were found."""

    texts: Sequence[str]
    """As many as were given, in the same order."""
    redactions: Mapping[str, int] = field(default_factory=dict)
    hold_for: Sequence[str] = ()
    """Kinds of data in them that the rules of the project hold back."""
    unchecked_languages: Sequence[str] = ()
    allows_unchecked_language: bool = False
    redaction_version: str = ""


class Cleaner(Protocol):
    """Removes personal data, by the rules of the project. The rules belong to ``curation``."""

    def problem(self) -> str | None:
        """Why it cannot work at all."""
        ...

    def clean(self, project_id: str, texts: Sequence[str]) -> Cleaned: ...


JOB_IMPORT = "traces.import"
JOB_REWRITE = "traces.rewrite"
JOB_GROUP = "traces.group"
JOB_FOLLOW_UP = "traces.follow_up"


class Jobs(Protocol):
    """Puts work into the list that the user sees."""

    def submit(
        self,
        kind: str,
        payload: Mapping[str, object],
        project_id: str,
        *,
        title: str,
        screen_path: str,
    ) -> str: ...

    def is_active(self, job_id: str) -> bool: ...

    def cancel(self, job_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class Ports:
    session: OpenSession
    read_session: OpenSession
    publish: Publish
    security: Security
    projects: Callable[[], Projects]
    router: Callable[[], Router]
    versions: Callable[[], Registry]
    datasets: Callable[[], Datasets]
    catalogue: Callable[[], Catalogue]
    llm: Callable[[], Llm]
    gates: Callable[[], Gates]
    cleaner: Cleaner
    jobs: Jobs
    now: Callable[[], datetime]

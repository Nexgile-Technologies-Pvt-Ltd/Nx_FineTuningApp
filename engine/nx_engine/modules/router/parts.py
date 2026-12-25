"""What `router` needs from the rest of the app. Tests put in stand-ins."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Gates, Registry
from nx_engine.contracts.security import Security
from nx_engine.contracts.serving import Serving
from nx_engine.contracts.traces import Traces
from nx_engine.core import events, jobs
from nx_engine.core.types import utc_now

type OpenSession = Callable[[], AbstractContextManager[Session]]
type Publish = Callable[[str, Mapping[str, object]], None]
type Listen = Callable[[Sequence[str], events.Listener], Callable[[], None]]


@dataclass(frozen=True, slots=True, kw_only=True)
class Parts:
    session: OpenSession
    read_session: OpenSession
    projects: Projects
    serving: Serving
    registry: Registry
    gates: Gates
    catalogue: Catalogue
    pricing: Pricing
    evaluation: Evaluation
    datasets: Datasets
    cost: Cost
    security: Security
    traces: Traces
    publish: Publish
    folder: Callable[[], Path]
    """Where the gateway keeps its own files."""
    clock: Callable[[], datetime] = utc_now
    submit: Callable[..., str] = jobs.submit
    listen: Listen = events.subscribe


class _Later:
    def __init__(self, find: Callable[[], object]) -> None:
        self._find = find

    def __getattr__(self, name: str) -> Any:
        return getattr(self._find(), name)


def later[C](find: Callable[[], C]) -> C:
    """Look another module up at each call, so that a missing one gives its error only
    when it is needed."""
    return cast(C, _Later(find))

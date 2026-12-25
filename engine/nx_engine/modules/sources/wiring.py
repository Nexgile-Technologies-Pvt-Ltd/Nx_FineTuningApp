"""Connects this module to the real core.

``core.jobs`` (#28) and ``core.events`` do not exist yet. Until they land, the small
classes below do the same work inside this module. Their jobs do not survive a restart,
so the module stays hidden (``enabled = false``) as long as they are here.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from queue import SimpleQueue
from typing import Any

from nx_engine.contracts.compute import Compute
from nx_engine.contracts.security import Security
from nx_engine.core import artifacts, db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.sources.extraction import Extractor
from nx_engine.modules.sources.parsers import Parser
from nx_engine.modules.sources.parsing import ParserByType
from nx_engine.modules.sources.parsing.docling import DoclingParser
from nx_engine.modules.sources.parsing.packs import find_reader
from nx_engine.modules.sources.ports import ARTIFACT_PAGE_IMAGE, JOB_READ, JOB_SYNC, Ports
from nx_engine.modules.sources.service import SourcesService

log = logging.getLogger(__name__)


class OneThreadJobs:
    """Runs one job after the other in the background, until ``core.jobs`` is here."""

    def __init__(self) -> None:
        self.handlers: dict[str, Callable[[Mapping[str, Any]], object]] = {}
        self._waiting: SimpleQueue[tuple[str, Mapping[str, object]]] = SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def submit(self, kind: str, payload: Mapping[str, object], project_id: str) -> str:
        self._waiting.put((kind, dict(payload)))
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="sources")
                self._thread.start()
        return new_id()

    def _run(self) -> None:
        while True:
            kind, payload = self._waiting.get()
            try:
                self.handlers[kind](payload)
            except Exception:
                log.exception("The job %s failed", kind)


class LoggedEvents:
    """Notes events in the log, until ``core.events`` is here."""

    def publish(self, topic: str, data: Mapping[str, object]) -> None:
        log.debug("%s for %s", topic, data.get("document_id") or data.get("source_id"))


_readers: list[DoclingParser] = []


def connect(parser: Parser | None = None) -> SourcesService:
    jobs = OneThreadJobs()
    ports = Ports(
        session=db.session,
        read_session=db.read_session,
        artifacts=artifacts,
        events=LoggedEvents(),
        security=registry.get(Security),
        jobs=jobs,
        now=utc_now,
    )
    service = SourcesService(ports)
    if parser is None:
        docling = DoclingParser(
            find_reader(lambda: registry.get(Compute)),
            lambda picture: artifacts.put(picture, ARTIFACT_PAGE_IMAGE),
        )
        _readers.append(docling)
        parser = ParserByType(docling)
    chosen = parser

    def read(payload: Mapping[str, Any]) -> None:
        Extractor(ports, chosen).run(payload["project_id"], payload.get("source_id"))

    jobs.handlers = {JOB_SYNC: service.run_sync, JOB_READ: read}
    return service


def disconnect() -> None:
    """Ends the programs that were started, and removes their folders."""
    while _readers:
        _readers.pop().close()

"""Connects this module to the real core.

``core.artifacts`` (#27), ``core.jobs`` (#28) and ``core.events`` do not exist yet.
Until they land, the small classes below do the same work inside this module. They
are not encrypted and do not survive a restart, so the module stays hidden
(``enabled = false``) as long as they are here.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from queue import SimpleQueue
from typing import Any, BinaryIO, cast

from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.sources.extraction import Extractor
from nx_engine.modules.sources.parsers import Parser
from nx_engine.modules.sources.parsing import default_parser
from nx_engine.modules.sources.ports import JOB_READ, JOB_SYNC, Ports
from nx_engine.modules.sources.service import SourcesService

log = logging.getLogger(__name__)
_BLOCK = 1024 * 1024


class FolderArtifacts:
    """Files named by their digest, until ``core.artifacts`` is here."""

    def __init__(self, folder: Callable[[], Path]) -> None:
        self._folder = folder

    def put(self, stream: BinaryIO, kind: str) -> str:
        folder = self._folder()
        folder.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as file:
            try:
                while block := stream.read(_BLOCK):
                    digest.update(block)
                    file.write(block)
            except BaseException:
                file.close()
                Path(file.name).unlink()
                raise
        os.replace(file.name, folder / digest.hexdigest())
        return digest.hexdigest()

    def open(self, digest: str) -> AbstractContextManager[BinaryIO]:
        return cast(AbstractContextManager[BinaryIO], (self._folder() / digest).open("rb"))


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


def connect(parser: Parser | None = None) -> SourcesService:
    jobs = OneThreadJobs()
    ports = Ports(
        session=db.session,
        read_session=db.read_session,
        artifacts=FolderArtifacts(lambda: db.current().path.parent / "artifacts"),
        events=LoggedEvents(),
        security=registry.get(Security),
        jobs=jobs,
        now=utc_now,
    )
    service = SourcesService(ports)
    chosen = parser or default_parser()

    def read(payload: Mapping[str, Any]) -> None:
        Extractor(ports, chosen).run(payload["project_id"], payload.get("source_id"))

    jobs.handlers = {JOB_SYNC: service.run_sync, JOB_READ: read}
    return service

"""Connects this module to the core, and keeps what belongs to the open workspace."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nx_engine.contracts.compute import Compute
from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import Sources, SourcesError
from nx_engine.core import artifacts, db, events, jobs, registry
from nx_engine.core.types import utc_now
from nx_engine.modules.sources.extraction import Extractor
from nx_engine.modules.sources.parsers import Parser
from nx_engine.modules.sources.parsing import ParserByType
from nx_engine.modules.sources.parsing.docling import DoclingParser
from nx_engine.modules.sources.parsing.packs import find_reader
from nx_engine.modules.sources.ports import ARTIFACT_PAGE_IMAGE, JOB_READ, JOB_SYNC, Ports
from nx_engine.modules.sources.service import SourcesService
from nx_engine.modules.sources.work import Report, ShouldStop, Task, Works


@dataclass(frozen=True)
class _Open:
    service: SourcesService
    parser: Parser
    reader: DoclingParser
    works: Works
    tasks: Mapping[str, Task]


_open: _Open | None = None


def connect() -> SourcesService:
    """Makes the service for the open workspace."""
    global _open
    ports = Ports(
        session=db.session,
        read_session=db.read_session,
        artifacts=artifacts,
        events=events,
        security=registry.get(Security),
        jobs=jobs,
        now=utc_now,
    )
    service = SourcesService(ports)
    reader = DoclingParser(
        find_reader(lambda: registry.get(Compute)),
        lambda picture: artifacts.put(picture, ARTIFACT_PAGE_IMAGE),
    )
    parser = ParserByType(reader)

    def sync(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> Mapping[str, Any]:
        done = service.get_sync(service.run_sync(payload, progress=report, should_stop=stop))
        if done.error is not None:
            raise jobs.JobFailedError(done.error, next_step=done.error_next_step or "Sync again.")
        return {"sync_id": done.id}

    def read(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> Mapping[str, Any]:
        extractor = Extractor(ports, parser, progress=report, should_stop=stop)
        extractor.run(payload["project_id"], payload.get("source_id"))
        return dict(extractor.counts)

    tasks = {JOB_SYNC: sync, JOB_READ: read}
    _open = _Open(service, parser, reader, Works(), tasks)
    return service


def disconnect() -> None:
    """Ends all work and the program that reads files. The next start goes on with the rest."""
    global _open
    if _open is not None:
        _open.works.close()
        _open.reader.close()
        _open = None


def _here() -> _Open:
    registry.get(Sources)  # makes it, when nothing in this workspace has asked for it yet
    if _open is None:
        raise RuntimeError("the module `sources` is played by its stand-in")
    return _open


def works() -> Works:
    return _here().works


def begin_work(job_id: str, kind: str, payload: Mapping[str, Any]) -> bool:
    here = _here()
    # One sync of a source at a time, and one reading in all, because it needs much memory.
    lane = f"{kind}/{payload['source_id']}" if kind != JOB_READ else kind
    return here.works.begin(job_id, lane, _explained(here.tasks[kind]), payload)


def stop_work(job_id: str) -> None:
    if _open is not None:
        _open.works.stop(job_id)


def _explained(task: Task) -> Task:
    """A job shows the words of an ``AppError`` only."""

    def run(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> Mapping[str, Any]:
        try:
            return task(payload, report, stop)
        except SourcesError as error:
            raise jobs.JobFailedError(error.detail, next_step=error.next_step) from error

    return run

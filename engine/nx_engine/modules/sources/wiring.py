"""Connects this module to the core, and keeps what belongs to the open workspace."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from nx_engine.contracts.compute import Compute
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import GateOpenError, Gates
from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import Sources, SourcesError
from nx_engine.core import artifacts, db, events, host, jobs, registry
from nx_engine.core.types import utc_now
from nx_engine.modules.sources.extraction import Extractor
from nx_engine.modules.sources.parsers import Parser
from nx_engine.modules.sources.parsing import ParserByType
from nx_engine.modules.sources.parsing.docling import DoclingParser
from nx_engine.modules.sources.parsing.light import LightParser
from nx_engine.modules.sources.parsing.packs import find_reader
from nx_engine.modules.sources.ports import (
    ARTIFACT_PAGE_IMAGE,
    JOB_COMPARE,
    JOB_PREVIEW,
    JOB_READ,
    JOB_SYNC,
    JobNow,
    Ports,
)
from nx_engine.modules.sources.readers import ReaderKind
from nx_engine.modules.sources.schedule import Ticker
from nx_engine.modules.sources.service import SourcesService
from nx_engine.modules.sources.work import Report, ShouldStop, Task, Works


class _Artifacts:
    """The file store of the core, as this module needs it."""

    working_for = staticmethod(artifacts.working_for)
    put = staticmethod(artifacts.put)
    open = staticmethod(artifacts.open)
    use = staticmethod(artifacts.use)
    release = staticmethod(artifacts.release)

    @staticmethod
    def delete_unused(digest: str) -> None:
        with suppress(artifacts.FileInUseError):
            artifacts.delete(digest)


class _Jobs:
    """The jobs of the core, as this module needs them."""

    submit = staticmethod(jobs.submit)

    @staticmethod
    def state(job_id: str) -> JobNow | None:
        try:
            now = jobs.get(job_id).state
        except jobs.JobNotFoundError:
            return None
        return JobNow(now.value) if now in jobs.ACTIVE else None

    @staticmethod
    def cancel(job_id: str) -> None:
        with suppress(jobs.JobNotFoundError, jobs.JobStateError):
            jobs.cancel(job_id)


@dataclass(frozen=True)
class _Open:
    service: SourcesService
    parser: Parser
    reader: DoclingParser
    works: Works
    ticker: Ticker
    tasks: Mapping[str, Task]


_open: _Open | None = None


def connect() -> SourcesService:
    """Makes the service for the open workspace."""
    global _open
    ports = Ports(
        session=db.session,
        read_session=db.read_session,
        artifacts=_Artifacts(),
        events=events,
        security=registry.get(Security),
        jobs=_Jobs(),
        gates=lambda: registry.get(Gates),
        projects=lambda: registry.get(Projects),
        now=utc_now,
        directory=lambda: registry.get(Security).identity.login_directory(),
        is_server=host.current().is_server,
    )
    service = SourcesService(ports)
    reader = DoclingParser(
        find_reader(lambda: registry.get(Compute)),
        lambda picture: artifacts.put(picture, ARTIFACT_PAGE_IMAGE),
    )
    parser = ParserByType(
        {
            ReaderKind.DOCUMENTS: reader,
            ReaderKind.BUILT_IN: LightParser(),
            ReaderKind.SERVER: service.server.parser,
        }
    )

    def sync(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> Mapping[str, Any]:
        try:
            done = service.get_sync(service.run_sync(payload, progress=report, should_stop=stop))
        except GateOpenError as error:
            raise jobs.JobFailedError(error.detail, next_step=error.next_step) from None
        if done.error is not None:
            raise jobs.JobFailedError(done.error, next_step=done.error_next_step or "Sync again.")
        return {"sync_id": done.id}

    def read(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> Mapping[str, Any]:
        extractor = Extractor(ports, parser, progress=report, should_stop=stop)
        extractor.run(payload["project_id"], payload.get("source_id"))
        return dict(extractor.counts)

    def preview(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> Mapping[str, Any]:
        done = service.run_preview(payload, progress=report, should_stop=stop)
        if done is not None and done.error is not None:
            raise jobs.JobFailedError(done.error, next_step=done.error_next_step or "Try again.")
        return {"found": done.found if done is not None else 0}

    def compare(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> Mapping[str, Any]:
        extractor = Extractor(ports, parser, progress=report, should_stop=stop)
        service.comparisons.run(payload, extractor)
        return {}

    tasks = {JOB_SYNC: sync, JOB_READ: read, JOB_PREVIEW: preview, JOB_COMPARE: compare}
    _open = _Open(service, parser, reader, Works(), Ticker(service.start_due_syncs), tasks)
    return service


def begin() -> None:
    """The workspace is open: other modules can ask, and syncs start by themselves."""
    here = _here()
    registry.get(Projects).register(here.service.of_a_project)
    here.ticker.start()


def disconnect() -> None:
    """Ends all work and the program that reads files. The next start goes on with the rest."""
    global _open
    if _open is not None:
        _open.ticker.close()
        _open.service.connections.close()
        _open.works.close()
        _open.reader.close()
        _open = None


def _here() -> _Open:
    registry.get(Sources)  # makes it, when nothing in this workspace has asked for it yet
    if _open is None:
        raise RuntimeError("the module `sources` is played by its stand-in")
    return _open


def has_document_reader() -> bool:
    """Whether the add-on that reads every type of file is installed."""
    return _open is not None and _open.reader.is_installed()


def works() -> Works:
    return _here().works


def begin_work(job_id: str, kind: str, payload: Mapping[str, Any]) -> bool:
    here = _here()
    # One sync of a source at a time, and one reading in all, because it needs much memory.
    reads = kind in {JOB_READ, JOB_COMPARE}
    lane = JOB_READ if reads else f"{kind}/{payload['source_id']}"
    task = _in_project(jobs.get(job_id).project_id, _explained(here.tasks[kind]))
    return here.works.begin(job_id, lane, task, payload)


def stop_work(job_id: str) -> None:
    if _open is not None:
        _open.works.stop(job_id)


def _in_project(project_id: str | None, task: Task) -> Task:
    """A thread does not know the project of its job, and its files would be for everybody."""

    def run(
        payload: Mapping[str, Any], report: Report, should_stop: ShouldStop
    ) -> Mapping[str, Any]:
        with artifacts.working_for(project_id):
            return task(payload, report, should_stop)

    return run


def _explained(task: Task) -> Task:
    """A job shows the words of an ``AppError`` only."""

    def run(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> Mapping[str, Any]:
        try:
            return task(payload, report, stop)
        except SourcesError as error:
            raise jobs.JobFailedError(error.detail, next_step=error.next_step) from error

    return run

"""The jobs of this module.

An import reads a file from the memory of the engine, so each of its steps runs there. The others
work in a thread of the engine, which the job follows, because a step can take minutes.
"""

from __future__ import annotations

import time
from typing import Any

from nx_engine.contracts.traces import TracesError
from nx_engine.core import jobs
from nx_engine.core.bridge import in_engine
from nx_engine.modules.traces.ports import JOB_FOLLOW_UP, JOB_GROUP, JOB_IMPORT, JOB_REWRITE


@jobs.handler(JOB_IMPORT, title="Import traces", parallel=2)
def import_file(job: jobs.Running, payload: dict[str, Any]) -> object:
    import_id = payload["import_id"]
    while True:
        if job.stopping:
            _end(import_id, "cancelled", None)
            job.save(None)
            return {}
        try:
            done, total, is_over = _step(import_id)
        except jobs.JobFailedError as error:
            _end(import_id, "failed", error.detail)
            raise
        job.progress(done, total)
        if is_over:
            return _end(import_id, "done", None)


@in_engine
def _step(import_id: str) -> tuple[int, int, bool]:
    from nx_engine.modules.traces.wiring import service

    imports = service().imports
    try:
        done, is_over = imports.step(import_id)
        total = imports.total(import_id)
    except TracesError as error:
        raise jobs.JobFailedError(error.detail, next_step=error.next_step) from error
    return done, total, is_over


@in_engine
def _end(import_id: str, state: str, problem: str | None) -> dict[str, Any]:
    from nx_engine.modules.traces.imports.work import ImportState
    from nx_engine.modules.traces.wiring import service

    imports = service().imports
    imports.end(import_id, ImportState(state), problem)
    return {"stored": imports.row(import_id).counts.get("stored", 0)}


LOOK_EVERY = 0.3
"""Seconds between two looks at the work."""


def _work_ended(job: jobs.Job) -> None:
    """Also when somebody cancelled it while it waited, or its process ended by force."""
    from nx_engine.modules.traces.wiring import service
    from nx_engine.modules.traces.work import TraceWorkState

    is_failed = job.state is jobs.JobState.FAILED
    service().works[job.kind].end(
        job.payload["work_id"],
        TraceWorkState.FAILED if is_failed else TraceWorkState.CANCELLED,
        job.reason,
        job.next_step,
    )


@jobs.handler(
    JOB_REWRITE, title="Write better answers", resumable=True, parallel=2, on_end=_work_ended
)
def rewrite(job: jobs.Running, payload: dict[str, Any]) -> object:
    return _follow(job, JOB_REWRITE, payload["work_id"])


@jobs.handler(
    JOB_GROUP, title="Group failures into themes", resumable=True, parallel=1, on_end=_work_ended
)
def group(job: jobs.Running, payload: dict[str, Any]) -> object:
    return _follow(job, JOB_GROUP, payload["work_id"])


@jobs.handler(
    JOB_FOLLOW_UP,
    title="Count the themes of failures again",
    resumable=True,
    parallel=1,
    on_end=_work_ended,
)
def follow_up(job: jobs.Running, payload: dict[str, Any]) -> object:
    return _follow(job, JOB_FOLLOW_UP, payload["work_id"])


def _follow(job: jobs.Running, kind: str, work_id: str) -> object:
    while True:
        _begin_work(kind, work_id)
        while True:
            done, total, is_over = _look_at_work(kind, work_id)
            job.progress(done, total)
            if job.stopping:
                _halt_work(kind, work_id)
                # The job ends here, or goes on when the user has changed their mind.
                job.save(None)
                break
            if is_over:
                return _finish_work(kind, work_id)
            time.sleep(LOOK_EVERY)


@in_engine
def _begin_work(kind: str, work_id: str) -> None:
    from nx_engine.modules.traces.wiring import service

    service().works[kind].begin(work_id)


@in_engine
def _look_at_work(kind: str, work_id: str) -> tuple[int, int, bool]:
    from nx_engine.modules.traces.wiring import service

    try:
        far = service().works[kind].how_far(work_id)
    except TracesError as error:
        raise jobs.JobFailedError(error.detail, next_step=error.next_step) from error
    return far.done, far.total, far.is_over


@in_engine
def _halt_work(kind: str, work_id: str) -> None:
    from nx_engine.modules.traces.wiring import service

    service().works[kind].halt(work_id)


@in_engine
def _finish_work(kind: str, work_id: str) -> dict[str, Any]:
    from nx_engine.modules.traces.wiring import service
    from nx_engine.modules.traces.work import TraceWorkState

    return dict(service().works[kind].end(work_id, TraceWorkState.DONE))

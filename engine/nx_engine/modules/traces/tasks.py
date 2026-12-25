"""The jobs of this module.

An import reads a file from the memory of the engine, so each of its steps runs there. Better
answers are written in a thread of the engine, which the job follows, because a step can take
minutes.
"""

from __future__ import annotations

import time
from typing import Any

from nx_engine.contracts.traces import TracesError
from nx_engine.core import jobs
from nx_engine.core.bridge import in_engine
from nx_engine.modules.traces.ports import JOB_IMPORT, JOB_REWRITE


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


def _rewrite_ended(job: jobs.Job) -> None:
    """Also when somebody cancelled it while it waited, or its process ended by force."""
    from nx_engine.modules.traces.rewriting import RewriteState
    from nx_engine.modules.traces.wiring import service

    is_failed = job.state is jobs.JobState.FAILED
    service().rewriting.end(
        job.payload["rewrite_id"],
        RewriteState.FAILED if is_failed else RewriteState.CANCELLED,
        job.reason,
        job.next_step,
    )


@jobs.handler(
    JOB_REWRITE, title="Write better answers", resumable=True, parallel=2, on_end=_rewrite_ended
)
def rewrite(job: jobs.Running, payload: dict[str, Any]) -> object:
    rewrite_id = payload["rewrite_id"]
    while True:
        _begin_rewrite(rewrite_id)
        while True:
            done, total, is_over = _follow_rewrite(rewrite_id)
            job.progress(done, total)
            if job.stopping:
                _halt_rewrite(rewrite_id)
                # The job ends here, or goes on when the user has changed their mind.
                job.save(None)
                break
            if is_over:
                return _finish_rewrite(rewrite_id)
            time.sleep(LOOK_EVERY)


@in_engine
def _begin_rewrite(rewrite_id: str) -> None:
    from nx_engine.modules.traces.wiring import service

    service().rewriting.begin(rewrite_id)


@in_engine
def _follow_rewrite(rewrite_id: str) -> tuple[int, int, bool]:
    from nx_engine.modules.traces.wiring import service

    try:
        far = service().rewriting.how_far(rewrite_id)
    except TracesError as error:
        raise jobs.JobFailedError(error.detail, next_step=error.next_step) from error
    return far.done, far.total, far.is_over


@in_engine
def _halt_rewrite(rewrite_id: str) -> None:
    from nx_engine.modules.traces.wiring import service

    service().rewriting.halt(rewrite_id)


@in_engine
def _finish_rewrite(rewrite_id: str) -> dict[str, Any]:
    from nx_engine.modules.traces.rewriting import RewriteState
    from nx_engine.modules.traces.wiring import service

    rewriting = service().rewriting
    rewriting.end(rewrite_id, RewriteState.DONE)
    return dict(rewriting.row(rewrite_id).counts)

"""The job that imports a file. The file is in the memory of the engine, so each step runs there."""

from __future__ import annotations

from typing import Any

from nx_engine.contracts.traces import TracesError
from nx_engine.core import jobs
from nx_engine.core.bridge import in_engine
from nx_engine.modules.traces.ports import JOB_IMPORT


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

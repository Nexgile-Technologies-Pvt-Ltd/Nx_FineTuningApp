"""The jobs of this module. Each one follows work in the engine, see ``work.py``."""

from __future__ import annotations

import time
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from nx_engine.core import jobs
from nx_engine.core.bridge import in_engine
from nx_engine.modules.sources.ports import JOB_COMPARE, JOB_PREVIEW, JOB_READ, JOB_SYNC

LOOK_EVERY = 0.2
"""Seconds between two looks at the work."""
_LONGEST = timedelta(days=7)
"""A first sync of a large archive over a slow line can take days."""


def _ended(job: jobs.Job) -> None:
    # Also when the process of the job was ended by force and could not say so itself.
    from nx_engine.modules.sources import wiring

    wiring.stop_work(job.id)


@jobs.handler(
    JOB_SYNC, title="Sync", resumable=True, parallel=2, time_limit=_LONGEST, on_end=_ended
)
def sync(job: jobs.Running, payload: dict[str, Any]) -> object:
    return _follow(job, JOB_SYNC, payload)


@jobs.handler(JOB_READ, title="Read documents", resumable=True, time_limit=_LONGEST, on_end=_ended)
def read(job: jobs.Running, payload: dict[str, Any]) -> object:
    return _follow(job, JOB_READ, payload)


@jobs.handler(JOB_PREVIEW, title="Look at a source", resumable=True, parallel=2, on_end=_ended)
def preview(job: jobs.Running, payload: dict[str, Any]) -> object:
    return _follow(job, JOB_PREVIEW, payload)


@jobs.handler(JOB_COMPARE, title="Compare two readers", resumable=True, parallel=2, on_end=_ended)
def compare(job: jobs.Running, payload: dict[str, Any]) -> object:
    return _follow(job, JOB_COMPARE, payload)


def _follow(job: jobs.Running, kind: str, payload: dict[str, Any]) -> object:
    while True:
        while not _begin(job.id, kind, payload):
            job.progress(0, None, "Waits for other work on the same source.")
            if job.stopping:
                job.save(None)
            time.sleep(LOOK_EVERY)
        while True:
            done, total, is_over = _how_far(job.id)
            job.progress(done, total)
            if is_over:
                return _result(job.id)
            if job.stopping:
                _stop(job.id)
                # The job ends here, or goes on when the user has changed their mind. Then the
                # work starts again and passes over everything that it has already done.
                job.save(None)
                break
            time.sleep(LOOK_EVERY)


@in_engine
def _begin(job_id: str, kind: str, payload: dict[str, Any]) -> bool:
    from nx_engine.modules.sources import wiring

    return wiring.begin_work(job_id, kind, payload)


@in_engine
def _how_far(job_id: str) -> tuple[int, int | None, bool]:
    from nx_engine.modules.sources import wiring

    far = wiring.works().how_far(job_id)
    return far.done, far.total, far.is_over


@in_engine
def _stop(job_id: str) -> None:
    from nx_engine.modules.sources import wiring

    wiring.stop_work(job_id)


@in_engine
def _result(job_id: str) -> Mapping[str, Any]:
    from nx_engine.modules.sources import wiring

    return dict(wiring.works().take_result(job_id))

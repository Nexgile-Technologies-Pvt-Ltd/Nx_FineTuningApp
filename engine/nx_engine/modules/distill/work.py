"""The two jobs of a distillation. Their handlers run in a process of their own.

A job ends as "succeeded" also when the run has to wait for a person, because the job has done
what it could. Its result says how the run goes on, and `Flow.a_job_has_ended` reads it.
"""

from __future__ import annotations

import time
from dataclasses import asdict
from datetime import timedelta
from typing import Any, Literal, cast

from nx_engine.contracts.distill import Distill
from nx_engine.core import jobs, registry

from .dataset import Frozen
from .teacher import Stopped

ANSWER = "distill.answer"
DATASET = "distill.dataset"

LOOK_EVERY = 0.5
_LONGEST = timedelta(days=14)

type End = Literal["done", "waits", "stopped"]


def _service() -> Any:
    """The one that belongs to the open workspace."""
    return cast(Any, registry.get(Distill))


def _ended(job: jobs.Job) -> None:
    _service().flow.a_job_has_ended(job)


@jobs.handler(
    ANSWER,
    title="Let the teacher answer",
    resumable=True,
    retries=2,
    time_limit=_LONGEST,
    parallel=2,
    on_end=_ended,
)
def answer(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    run_id = str(payload["run_id"])
    job.in_engine(_begin, run_id)
    while True:
        done, total, is_over = job.in_engine(_how_far, run_id)
        job.progress(done, total or None)
        if job.stopping:
            job.in_engine(_stop, run_id)
            job.save(None)  # The job ends here, or goes on when the user has changed their mind.
            job.in_engine(_begin, run_id)
        elif is_over:
            return job.in_engine(_outcome, run_id)
        time.sleep(LOOK_EVERY)


def _begin(run_id: str) -> None:
    _service().teacher.begin(run_id)


def _how_far(run_id: str) -> tuple[int, int, bool]:
    return cast(tuple[int, int, bool], _service().teacher.how_far(run_id))


def _stop(run_id: str) -> None:
    _service().teacher.stop(run_id)


def _outcome(run_id: str) -> dict[str, Any]:
    work = _service().teacher.outcome(run_id)
    if work.broken:
        raise jobs.JobFailedError(
            "Something went wrong inside the app. The answers that arrived are saved.",
            next_step="Go on with the run. If it stops again, send the log to support.",
        )
    if work.stopped is not None:
        return _stopped(work.stopped)
    return {"end": "done"}


@jobs.handler(
    DATASET,
    title="Make a dataset from the answers",
    resumable=True,
    retries=1,
    on_end=_ended,
)
def dataset(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    job.save(None)
    return job.in_engine(_next_part, str(payload["run_id"]), bool(payload.get("check_again")))


def _next_part(run_id: str, check_again: bool) -> dict[str, Any]:
    end = _service().assembly.next_part(
        run_id, check_again=check_again, should_stop=jobs.asked_to_stop
    )
    if end is None:
        return {"end": "waits"}
    if isinstance(end, Frozen):
        return {"end": "done", **asdict(end)}
    return _stopped(end)


def _stopped(why: Stopped) -> dict[str, Any]:
    return {"end": "stopped", **why.as_data()}

"""Shows each test run in the list of jobs of the app.

The run itself works in a thread of the engine, because it needs the database, the key of the
blind cases and the model servers. The job starts it and follows it. So the user sees every run
beside all other slow work, and pauses or cancels it there. The app asks before it quits, and a
run goes on after a restart.

A job also ends as "succeeded" when the run was paused or cancelled on its own page: the state
of the run says what became of it.
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any, cast

from nx_engine.contracts.evaluation import Evaluation, RunNotFoundError, RunState
from nx_engine.core import jobs, registry
from nx_engine.core.types import PageRequest

RUN = "evaluation.run"
LOOK_EVERY = 0.3
_LONGEST = timedelta(days=14)
_AT_WORK = (RunState.QUEUED, RunState.RUNNING)


def hand_over(run_id: str, *, project_id: str, label: str, go_on: bool = True) -> None:
    """Start a job for this run, unless there is one. `go_on` wakes one that is paused."""
    known = _job_of(run_id)
    if known is None:
        _submit(run_id, project_id, f"Test of {label}")
    elif not go_on:
        return
    elif known.state is jobs.JobState.PAUSED or known.stopping == "pause":
        jobs.resume(known.id)
    elif known.state is jobs.JobState.RUNNING:
        # Paused and gone on so quickly that the job has not noticed.
        _go_on(run_id)


def _submit(run_id: str, project_id: str | None, title: str) -> None:
    path = f"/evaluation/runs/{run_id}"
    jobs.submit(RUN, {"run_id": run_id}, project_id, title=title, screen_path=path)


def _job_of(run_id: str) -> jobs.Job | None:
    cursor: str | None = None
    while True:
        page = jobs.find(PageRequest(limit=100, cursor=cursor), states=jobs.ACTIVE, kind=RUN)
        for job in page.items:
            if job.payload["run_id"] == run_id:
                return job
        if (cursor := page.next_cursor) is None:
            return None


def _runs() -> Any:
    """The ones of the open workspace."""
    return cast(Any, registry.get(Evaluation)).runs


def _ended(job: jobs.Job) -> None:
    run_id = str(job.payload["run_id"])
    try:
        if job.state is jobs.JobState.CANCELLED:
            _runs().cancel(run_id)
        elif job.state is jobs.JobState.SUCCEEDED and _runs().get(run_id).state in _AT_WORK:
            # Somebody paused the run and went on with it while this job was ending.
            _submit(run_id, job.project_id, job.title)
    except RunNotFoundError:
        pass  # Its model line was deleted.


@jobs.handler(
    RUN, title="Test a model", resumable=True, retries=2, time_limit=_LONGEST, on_end=_ended
)
def follow(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    run_id = str(payload["run_id"])
    job.in_engine(_go_on, run_id)
    while True:
        state, done, total, reason = job.in_engine(_how_far, run_id)
        job.progress(done, total or None)
        if state == RunState.FAILED:
            raise jobs.JobFailedError(
                reason or "The run stopped.",
                next_step="Open the run and start it again. It uses the answers that are there.",
            )
        if state not in _AT_WORK:
            return {"run": state}
        if job.stopping:
            job.in_engine(_pause, run_id)
            job.save(None)  # The job ends here, unless the user has changed their mind.
            job.in_engine(_go_on, run_id)
        time.sleep(LOOK_EVERY)


def _go_on(run_id: str) -> None:
    _runs().go_on(run_id)


def _pause(run_id: str) -> None:
    _runs().pause_with_its_job(run_id)


def _how_far(run_id: str) -> tuple[str, int, int, str | None]:
    run = _runs().get(run_id)
    return run.state.value, run.cases_done, run.cases_total, run.failure_reason

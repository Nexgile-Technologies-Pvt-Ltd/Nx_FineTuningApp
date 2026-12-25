"""Shows each work on a copy at another place in the list of jobs of the app.

The work itself happens in a thread of the engine, where the accounts and the door are. The job
starts it and follows it, so the user sees and cancels it there like all other slow work.
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from typing import Any

from nx_engine.core import jobs
from nx_engine.core.types import PageRequest
from nx_engine.modules.serving.models import OutsideRow
from nx_engine.modules.serving.outside.places import SCREEN
from nx_engine.modules.serving.outside.service import OutsideCopies, Step, What

JOB = "serving.outside"
LOOK_EVERY = 0.3
MEGABYTE = 1_000_000
_STEPS = {
    What.SEND: (Step.LOOK, Step.SEND, Step.START, Step.ASK, Step.DONE),
    What.CHECK: (Step.LOOK, Step.CHECK, Step.DONE),
    What.REMOVE: (Step.LOOK, Step.REMOVE, Step.DONE),
}


def submit(row: OutsideRow, project_id: str, what: What, title: str) -> str:
    return jobs.submit(
        JOB,
        {"copy_id": row.id, "what": what.value},
        project_id,
        title=title,
        screen_path=SCREEN,
    )


def at_work() -> dict[str, str]:
    """The copies that a job works on or will work on, each with its job."""
    page = jobs.find(PageRequest(limit=100), states=jobs.ACTIVE, kind=JOB)
    return {str(job.payload["copy_id"]): job.id for job in page.items}


def _copies() -> OutsideCopies:
    from nx_engine.modules.serving.service import service

    return service().outside


def _ended(job: jobs.Job) -> None:
    # This is called while the database is locked.
    copies, payload = _copies(), job.payload
    threading.Thread(
        target=copies.end,
        args=(str(payload["copy_id"]), What(str(payload["what"]))),
        name="serving-outside-ends",
    ).start()


@jobs.handler(
    JOB,
    title="Work on a copy at another place",
    resumable=True,
    time_limit=timedelta(hours=48),
    parallel=4,  # One that waits for a GPU there must not hold up the removal of another copy.
    on_end=_ended,
)
def work(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    """After a restart it goes on. What has arrived there already is not sent again."""
    copy_id, what = str(payload["copy_id"]), str(payload["what"])
    steps = _STEPS[What(what)]
    job.in_engine(_begin, copy_id, what)
    while True:
        found = job.in_engine(_look, copy_id, what)
        step = Step(found["step"])
        place = steps.index(step) if step in steps else 0
        job.progress(100 * place + found["percent"], 100 * (len(steps) - 1), found["text"])
        if found["problem"]:
            raise jobs.JobFailedError(found["problem"], next_step=found["next_step"])
        if step is Step.DONE:
            return {"copy_id": copy_id, "what": what}
        if job.stopping:
            job.in_engine(_stop, copy_id, what)
            job.save(None)  # The job ends here, unless the user has changed their mind.
            job.in_engine(_begin, copy_id, what)
        time.sleep(LOOK_EVERY)


def _begin(copy_id: str, what: str) -> None:
    _copies().begin(copy_id, What(what))


def _look(copy_id: str, what: str) -> dict[str, Any]:
    working = _copies().look_at(copy_id, What(what))
    found = {"step": Step.LOOK.value, "percent": 0, "text": "", "problem": None, "next_step": None}
    if working is None:
        problem = "Something else works on this copy now, or the app was closed."
        return {**found, "problem": problem, "next_step": "Look at the copy, then try again."}
    text = working.step.value
    if working.step is Step.SEND and working.size:
        found["percent"] = min(99, 100 * working.sent // working.size)
        text += f": {working.sent // MEGABYTE:,} of {working.size // MEGABYTE:,} MB"
    if working.waits_for and not working.is_over:
        text += f". {working.waits_for}"
    found |= {"step": working.step.value, "text": text}
    if working.problem:
        found["problem"] = working.problem.detail
        found["next_step"] = working.problem.next_step or "Try again."
    return found


def _stop(copy_id: str, what: str) -> None:
    _copies().pause(copy_id, What(what))

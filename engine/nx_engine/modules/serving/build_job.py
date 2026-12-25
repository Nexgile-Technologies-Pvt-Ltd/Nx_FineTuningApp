"""Shows each build in the list of jobs of the app.

The work itself happens in a thread of the engine, because it needs the model servers. The job
starts it and follows it, so the user sees and cancels it there like all other slow work.
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from typing import Any

from nx_engine.contracts.registry import Version
from nx_engine.core import jobs
from nx_engine.core.types import PageRequest
from nx_engine.modules.serving.builds import Builds, Step, form_with
from nx_engine.modules.serving.forms import Form

JOB = "serving.build"
LOOK_EVERY = 0.3
_STEPS = list(Step)


def submit(original: Version, form: Form, with_tests: bool) -> str:
    return jobs.submit(
        JOB,
        {
            "version_id": original.id,
            "server": form.engine.value,
            "bits": form.bits,
            "with_tests": with_tests,
        },
        original.project_id,
        title=f"Make {original.name} with {form.bits} bits ({form.method})",
        screen_path=f"/serving/builds/{original.id}",
    )


def at_work(original_id: str) -> dict[Form, str]:
    """The builds of a version that are being made or wait for their turn, each with its job."""
    page = jobs.find(PageRequest(limit=100), states=jobs.ACTIVE, kind=JOB)
    return {
        form_with(str(job.payload["server"]), int(job.payload["bits"])): job.id
        for job in page.items
        if job.payload["version_id"] == original_id
    }


def _builds() -> Builds:
    from nx_engine.modules.serving.service import service

    return service().builds


def _ended(job: jobs.Job) -> None:
    # Ending a model server takes seconds, and this is called while the database is locked.
    builds = _builds()
    threading.Thread(target=builds.end, args=(job.id,), name="serving-build-ends").start()


@jobs.handler(
    JOB,
    title="Make a smaller build",
    resumable=True,
    time_limit=timedelta(hours=24),
    on_end=_ended,
)
def make(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    """After a restart it begins again. The files that were made already are used again."""
    job.in_engine(_begin, job.id, payload)
    while True:
        step, result, problem, next_step = job.in_engine(_look, job.id)
        job.progress(step, len(_STEPS) - 1, _STEPS[step].value)
        if problem is not None:
            raise jobs.JobFailedError(problem, next_step=next_step or "Try again.")
        if result is not None:
            return result
        if job.stopping:
            job.in_engine(_stop, job.id)
            job.save(None)  # The job ends here, unless the user has changed their mind.
            job.in_engine(_begin, job.id, payload)
        time.sleep(LOOK_EVERY)


def _begin(job_id: str, payload: dict[str, Any]) -> None:
    form = form_with(str(payload["server"]), int(payload["bits"]))
    _builds().begin(
        job_id, str(payload["version_id"]), form, with_tests=bool(payload["with_tests"])
    )


def _look(job_id: str) -> tuple[int, dict[str, Any] | None, str | None, str | None]:
    making = _builds().look(job_id)
    if making is None:
        return 0, None, "The app was closed while the build was made.", "Make the build again."
    step = _STEPS.index(making.step)
    if making.problem:
        return step, None, making.problem.detail, making.problem.next_step
    if not making.is_over:
        return step, None, None, None
    done = {
        "version_id": making.version_id,
        "tests": list(making.tests),
        "no_tests": making.no_tests,
    }
    return step, done, None, None


def _stop(job_id: str) -> None:
    _builds().end(job_id)

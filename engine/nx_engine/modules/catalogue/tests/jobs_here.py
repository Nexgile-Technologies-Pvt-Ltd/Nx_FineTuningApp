"""`core.jobs` for quick tests: the real handler in a thread, not in a process of its own.

`test_catalogue_files_api.py` runs the same handler in real job processes.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from nx_engine.contracts.catalogue import CatalogueError
from nx_engine.contracts.security import SecurityError
from nx_engine.core import db, jobs
from nx_engine.core.errors import AppError
from nx_engine.core.jobs import ACTIVE, FINAL, Job, JobState
from nx_engine.core.types import Page, PageRequest, utc_now
from nx_engine.modules.catalogue.weights import loads


class _Ended(Exception):
    pass


class _JobHere:
    def __init__(self, owner: JobsHere, job: Job) -> None:
        self._owner = owner
        self.id = job.id

    @property
    def stopping(self) -> bool:
        return self._owner.is_closing or self._owner.get(self.id).stopping is not None

    def progress(self, done: int, total: int | None = None, note: str | None = None) -> None:
        if self._owner.get(self.id).stopping == "cancel":
            raise _Ended

    def save(self, checkpoint: Any) -> None:
        if self.stopping:
            raise _Ended

    def in_engine(self, function: Callable[..., Any], *args: Any) -> Any:
        return function(*args)


class JobsHere:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._numbers = itertools.count(1)
        self.is_closing = False

    # --- what `core.jobs` offers ----------------------------------------------

    def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        title: str | None = None,
        screen_path: str | None = None,
    ) -> str:
        now = utc_now()
        job = Job(
            id=f"01900000-0000-7000-8000-{next(self._numbers):012d}",
            kind=kind,
            title=title or kind,
            state=JobState.QUEUED,
            project_id=None,
            screen_path=screen_path,
            payload=jobs.plain(payload, "payload"),
            attempt=0,
            done=None,
            total=None,
            note=None,
            checkpoint=None,
            result=None,
            code=None,
            reason=None,
            next_step=None,
            seconds=0,
            created_at=now,
            started_at=None,
            finished_at=None,
            changed_at=now,
        )
        self._jobs[job.id] = job
        db.after_commit(lambda: self._start(job.id))
        return job.id

    def get(self, job_id: str) -> Job:
        if job_id not in self._jobs:
            raise jobs.JobNotFoundError
        return self._jobs[job_id]

    def find(self, page: PageRequest, *, kind: str | None = None) -> Page[Any]:
        return Page[Any](items=list(reversed(self._jobs.values()))[: page.limit])

    def pause(self, job_id: str) -> Job:
        return self._stop(job_id, "pause")

    def cancel(self, job_id: str) -> Job:
        if self.get(job_id).state in FINAL:
            return self.get(job_id)
        return self._stop(job_id, "cancel")

    def resume(self, job_id: str) -> Job:
        if self.get(job_id).state is JobState.PAUSED:
            self._change(job_id, state=JobState.QUEUED)
            self._start(job_id)
        return self.get(job_id)

    def start_again(self, job_id: str) -> Job:
        if self.get(job_id).state not in ACTIVE:
            self._change(job_id, state=JobState.QUEUED, code=None, reason=None, next_step=None)
            db.after_commit(lambda: self._start(job_id))
        return self.get(job_id)

    # --- closing and opening the app --------------------------------------------

    def close(self) -> None:
        self.is_closing = True
        for thread in list(self._threads.values()):
            thread.join(15)

    def open(self) -> None:
        self.is_closing = False
        for job in list(self._jobs.values()):
            if job.state is JobState.QUEUED:
                self._start(job.id)

    # --- the runner ---------------------------------------------------------------

    def _change(self, job_id: str, **values: Any) -> None:
        self._jobs[job_id] = replace(self._jobs[job_id], **values)

    def _stop(self, job_id: str, how: Any) -> Job:
        job = self.get(job_id)
        if job.state is JobState.RUNNING:
            self._change(job_id, stopping=how)
            self._threads[job_id].join(15)
        else:
            self._finish(job_id, JobState.PAUSED if how == "pause" else JobState.CANCELLED)
        return self.get(job_id)

    def _start(self, job_id: str) -> None:
        self._change(job_id, state=JobState.RUNNING, attempt=self.get(job_id).attempt + 1)
        thread = threading.Thread(target=self._run, args=(job_id,), daemon=True)
        self._threads[job_id] = thread
        thread.start()

    def _run(self, job_id: str) -> None:
        job = self.get(job_id)
        try:
            loads.load(_JobHere(self, job), job.payload)  # type: ignore[arg-type]
        except _Ended:
            how = self.get(job_id).stopping
            ends = {"pause": JobState.PAUSED, "cancel": JobState.CANCELLED}
            self._finish(job_id, ends.get(how or "", JobState.QUEUED))
        except (AppError, CatalogueError, SecurityError) as error:
            problem = {"reason": error.detail, "next_step": error.next_step, "code": error.code}
            self._finish(job_id, JobState.FAILED, **problem)
        else:
            self._finish(job_id, JobState.SUCCEEDED)

    def _finish(self, job_id: str, state: JobState, **values: Any) -> None:
        ended = utc_now() if state in FINAL else None
        after = replace(self.get(job_id), state=state, stopping=None, finished_at=ended, **values)
        if state in FINAL:
            known = jobs.find_kind(after.kind)
            assert known and known.on_end
            with db.session():
                known.on_end(after)
        self._jobs[job_id] = after

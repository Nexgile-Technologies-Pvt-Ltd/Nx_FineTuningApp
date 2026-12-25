"""Slow work as real jobs: in a process of their own, with progress, pause, cancel and a clear end."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest

from nx_engine.contracts.curation import WorkNotFoundError
from nx_engine.core import jobs
from nx_engine.core.errors import ConflictError, NotFoundError
from nx_engine.core.jobs import JobState
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.curation.runs import Progress, RunKind
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument
from .test_chunks import chunks_of, heading, three

__all__ = ["three"]

KIND = RunKind.PRIVACY


def until(is_so: Callable[[], bool]) -> None:
    end = time.monotonic() + 20
    while not is_so():
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.02)


def test_one_run_at_a_time_and_cancel_keeps_what_is_done(service: CurationService) -> None:
    closed = threading.Event()

    def work(project_id: str, progress: Progress) -> None:
        assert project_id == PROJECT
        progress.total = 3
        progress.on_stop(closed.set)  # such as closing a call to a model
        progress.step()
        closed.wait(20)
        progress.step()

    service.runs.work[KIND] = work
    run = service.runs.start(KIND, PROJECT)
    with pytest.raises(ConflictError):
        service.runs.start(KIND, PROJECT)
    until(lambda: service.runs.get(run.id).done == 1)
    jobs.cancel(run.id)
    ended = jobs.wait(run.id)
    assert (ended.state, ended.done, ended.total) == (JobState.CANCELLED, 1, 3)
    assert closed.is_set()
    assert service.runs.latest(KIND, PROJECT) == ended

    # The next one can start at once.
    service.runs.work[KIND] = lambda _, progress: progress.counts.update(held=2)
    again = jobs.wait(service.runs.start(KIND, PROJECT).id)
    assert (again.state, again.result) == (JobState.SUCCEEDED, {"held": 2})


def test_a_paused_run_goes_on_with_the_rest(service: CurationService) -> None:
    waiting = ["one", "two", "three"]
    starts: list[int] = []

    def work(_: str, progress: Progress) -> None:
        starts.append(len(waiting))
        progress.total = len(waiting)
        while waiting:
            waiting.pop()
            progress.step()
            while len(starts) == 1:  # the first start does not get further than this
                progress.check()
                time.sleep(0.01)

    service.runs.work[KIND] = work
    run = service.runs.start(KIND, PROJECT)
    until(lambda: bool(starts))
    jobs.pause(run.id)
    until(lambda: service.runs.get(run.id).state is JobState.PAUSED)
    with pytest.raises(ConflictError):  # a paused run is not over
        service.runs.start(KIND, PROJECT)
    jobs.resume(run.id)
    ended = jobs.wait(run.id)
    assert (ended.state, ended.done, ended.total) == (JobState.SUCCEEDED, 2, 2)
    assert starts == [3, 2]


def test_a_failed_run_carries_a_reason(service: CurationService) -> None:
    def fails(_: str, __: Progress) -> None:
        raise ConflictError("The disk is full.", next_step="Free some space.")

    service.runs.work[KIND] = fails
    ended = jobs.wait(service.runs.start(KIND, PROJECT).id)
    assert (ended.state, ended.reason, ended.next_step) == (
        JobState.FAILED,
        "The disk is full.",
        "Free some space.",
    )


def test_a_job_of_another_part_is_no_run(service: CurationService) -> None:
    job_id = jobs.submit("curation.privacy", {"kind": "privacy"}, PROJECT)
    assert service.runs.get(jobs.wait(job_id).id).state is JobState.SUCCEEDED
    with pytest.raises(NotFoundError):
        service.runs.get("01900000-0000-7000-8000-00000000abcd")


def test_what_has_changed_is_checked_sorted_and_cut_in_one_run(
    service: CurationService, sources: FakeSources, add: AddDocument, three: list[str]
) -> None:
    """For a refresh of a model line, which may not start a full rebuild."""
    before = {chunk.document_id: chunk.id for chunk in chunks_of(service)}
    changed, *others = three
    add("Guide.pdf", heading("Limits"), "Claims up to 900 euros are paid.", document_id=changed)

    work_id = service.bring_up_to_date(PROJECT)
    jobs.wait(work_id)
    work = service.work(work_id)
    assert (work.state, work.done, work.total) == (JobState.SUCCEEDED, 1, 1)
    after = {chunk.document_id: chunk.id for chunk in chunks_of(service)}
    assert after[changed] != before[changed]
    assert all(after[document] == before[document] for document in others)

    again = service.bring_up_to_date(PROJECT)
    jobs.wait(again)
    assert (service.work(again).done, service.work(again).total) == (0, 0)


def test_an_update_that_runs_is_not_started_twice(service: CurationService) -> None:
    go_on = threading.Event()

    def waits(project_id: str, progress: Progress) -> None:
        go_on.wait(20)

    service.runs.work[RunKind.PRIVACY] = waits
    first = service.bring_up_to_date(PROJECT)
    assert service.bring_up_to_date(PROJECT) == first
    go_on.set()
    jobs.wait(first)
    with pytest.raises(WorkNotFoundError):
        service.work("unknown")
    with pytest.raises(WorkNotFoundError):
        service.work(jobs.submit(RunKind.PRIVACY.job, {"kind": RunKind.PRIVACY}, PROJECT))

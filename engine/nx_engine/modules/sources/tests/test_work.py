"""Work in a thread of the engine, and the jobs that follow it."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any

import pytest

from nx_engine.modules.sources.sync import Progress
from nx_engine.modules.sources.work import Report, ShouldStop, Works


def until_stopped(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> dict[str, Any]:
    report(Progress(1, 9))
    while not stop():
        threading.Event().wait(0.005)
    return {"stopped": True}


def at_once(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> dict[str, Any]:
    report(Progress(3, 3))
    return dict(payload)


def fails(payload: Mapping[str, Any], report: Report, stop: ShouldStop) -> dict[str, Any]:
    raise ValueError("made up")


def wait(works: Works, name: str) -> None:
    for _ in range(400):
        if works.how_far(name).is_over:
            return
        threading.Event().wait(0.005)
    raise AssertionError("the work does not end")


def test_the_result_waits_until_it_is_taken() -> None:
    works = Works()
    assert works.begin("job", "lane", at_once, {"n": 1})
    wait(works, "job")
    # The process of the job crashed and comes back: the work is not done again.
    assert works.begin("job", "lane", fails, {})
    assert (works.how_far("job").done, works.how_far("job").total) == (3, 3)
    assert works.take_result("job") == {"n": 1}


def test_an_error_reaches_the_job() -> None:
    works = Works()
    works.begin("job", "lane", fails, {})
    wait(works, "job")
    with pytest.raises(ValueError, match="made up"):
        works.take_result("job")


def test_a_lane_takes_one_at_a_time() -> None:
    works = Works()
    assert works.begin("first", "source-1", until_stopped, {})
    assert not works.begin("second", "source-1", at_once, {})
    assert works.begin("other", "source-2", at_once, {})
    works.stop("first")
    wait(works, "first")
    assert works.begin("second", "source-1", at_once, {})


def test_stopped_work_starts_again_and_is_never_taken_as_finished() -> None:
    works = Works()
    works.begin("job", "lane", until_stopped, {})
    works.stop("job")
    for _ in range(400):  # False as long as the stopped work has not ended.
        if works.begin("job", "lane", at_once, {"again": True}):
            break
        threading.Event().wait(0.005)
    wait(works, "job")
    assert works.take_result("job") == {"again": True}


def test_closing_ends_everything() -> None:
    works = Works()
    works.begin("job", "lane", until_stopped, {})
    works.close()
    assert not works.is_busy("lane")

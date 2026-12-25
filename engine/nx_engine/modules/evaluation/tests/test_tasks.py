"""The jobs of test runs, each in a real process of its own, as in the app."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.evaluation import Evaluation, EvaluationRun, RunState, Subject
from nx_engine.contracts.llm import GenerateRequest, Llm
from nx_engine.core import jobs, registry
from nx_engine.core.api import create_app
from nx_engine.core.jobs import JobState
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.evaluation import tasks
from nx_engine.modules.evaluation.service import EvaluationService
from nx_engine.modules.evaluation.tests.helpers import open_case
from nx_engine.testing import BASE_URL


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"evaluation"}),
        disable_modules=frozenset(
            {"catalogue", "datasets", "llm", "projects", "registry", "monitoring", "serving"}
        ),
    )


class App:
    """The engine with a model that answers when the test lets it."""

    def __init__(self) -> None:
        self.service = cast(EvaluationService, registry.get(Evaluation))
        self.go = threading.Event()
        self.asked = 0
        cast(FakeLlm, registry.get(Llm)).answer = self._answer
        self.test_set = self.service.test_sets.create(
            line_id=CLAIMS_LINE_ID, name="Sample", cases=[open_case(n) for n in range(12)]
        )

    def _answer(self, _request: GenerateRequest) -> str:
        self.asked += 1
        self.go.wait(20)
        return "Sample answer"

    def start(self) -> str:
        return self.service.run(self.test_set.id, Subject.stock_model(OPEN_STUDENT_ID)).id

    def run(self, run_id: str) -> EvaluationRun:
        return self.service.get_run(run_id)

    def jobs(self) -> list[jobs.Job]:
        """The oldest first."""
        return list(reversed(jobs.find(PageRequest(limit=50), kind=tasks.RUN).items))


@pytest.fixture
def app(client: TestClient) -> Any:
    made = App()
    yield made
    made.go.set()


def eventually(is_so: Callable[[], object], seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not is_so():
        assert time.monotonic() < end, "It did not happen in time."
        time.sleep(0.05)


def test_a_run_is_a_job_that_names_the_model_and_the_page(app: App) -> None:
    run_id = app.start()
    eventually(lambda: app.asked)
    (job,) = app.jobs()
    assert job.title == f"Test of {app.run(run_id).subject.label}"
    assert (job.project_id, job.screen_path) == (CLAIMS_PROJECT_ID, f"/evaluation/runs/{run_id}")
    app.go.set()
    eventually(lambda: app.jobs()[0].state is JobState.SUCCEEDED)
    assert app.run(run_id).state is RunState.SUCCEEDED
    assert app.jobs()[0].result == {"run": "succeeded"}


def test_paused_in_the_list_of_jobs_and_gone_on_there(app: App) -> None:
    run_id = app.start()
    eventually(lambda: app.asked)
    job_id = app.jobs()[0].id
    jobs.pause(job_id)
    eventually(lambda: jobs.get(job_id).state is JobState.PAUSED)
    paused = app.run(run_id)
    assert paused.state is RunState.PAUSED
    assert "list of jobs" in str(paused.failure_reason)
    app.go.set()
    jobs.resume(job_id)
    eventually(lambda: app.run(run_id).state is RunState.SUCCEEDED)
    assert len(app.jobs()) == 1


@pytest.mark.parametrize("state", [JobState.RUNNING, JobState.PAUSED])
def test_paused_in_the_list_of_jobs_and_gone_on_from_its_page(app: App, state: JobState) -> None:
    """Also while the job has not stopped yet."""
    run_id = app.start()
    eventually(lambda: app.asked)
    jobs.pause(app.jobs()[0].id)
    eventually(lambda: app.run(run_id).state is RunState.PAUSED)
    eventually(lambda: state is JobState.RUNNING or app.jobs()[0].state is state)
    app.go.set()
    app.service.runs.resume(run_id)
    eventually(lambda: app.run(run_id).state is RunState.SUCCEEDED)
    eventually(lambda: [job.state for job in app.jobs()] == [JobState.SUCCEEDED])


def test_paused_on_its_page_it_waits_for_that_person(app: App) -> None:
    run_id = app.start()
    eventually(lambda: app.asked)
    app.service.runs.pause(run_id)
    eventually(lambda: app.jobs()[0].state is JobState.SUCCEEDED)
    app.service.runs.go_on(run_id)
    assert app.run(run_id).state is RunState.PAUSED
    app.go.set()
    app.service.runs.resume(run_id)
    eventually(lambda: app.run(run_id).state is RunState.SUCCEEDED)
    eventually(lambda: [job.state for job in app.jobs()] == [JobState.SUCCEEDED] * 2)


def test_a_quick_pause_and_go_on_does_not_lose_the_run(app: App) -> None:
    run_id = app.start()
    eventually(lambda: app.asked)
    for _ in range(3):
        app.service.runs.pause(run_id)
        app.service.runs.resume(run_id)
    app.go.set()
    eventually(lambda: app.run(run_id).state is RunState.SUCCEEDED)


def test_cancelled_in_the_list_of_jobs(app: App) -> None:
    first, second = app.start(), app.start()
    eventually(lambda: app.asked)
    waits = app.jobs()[1]
    assert waits.state is JobState.QUEUED
    jobs.cancel(waits.id)
    assert app.run(second).state is RunState.CANCELLED
    jobs.cancel(app.jobs()[0].id)
    eventually(lambda: app.run(first).state is RunState.CANCELLED)
    asked = app.asked
    app.go.set()
    time.sleep(0.5)
    assert app.asked <= asked + 1


def test_a_run_that_fails_says_why_in_the_list_of_jobs(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    def break_down(*_: object) -> None:
        raise ValueError("SECRET")

    monkeypatch.setattr(app.service.runs._runner, "work", break_down)
    run_id = app.start()
    eventually(lambda: app.jobs()[0].state is JobState.FAILED)
    assert app.run(run_id).state is RunState.FAILED
    assert app.jobs()[0].reason == app.run(run_id).failure_reason
    assert "SECRET" not in str(app.jobs()[0])


def test_a_run_goes_on_after_a_restart(settings: Settings) -> None:
    with TestClient(create_app(settings), BASE_URL):
        before = App()
        run_id = before.start()
        eventually(lambda: before.asked)
        threading.Timer(0.5, before.go.set).start()  # The model still answers its last question.
    with TestClient(create_app(settings), BASE_URL):
        after = App()
        after.go.set()
        eventually(lambda: after.run(run_id).state is RunState.SUCCEEDED)
        eventually(lambda: [job.state for job in after.jobs()] == [JobState.SUCCEEDED])

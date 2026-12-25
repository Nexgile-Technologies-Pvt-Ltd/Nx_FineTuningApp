"""The two jobs in processes of their own, as in the app. Models and documents are stand-ins."""

from __future__ import annotations

import threading

import pytest

from nx_engine.contracts.llm import GenerateRequest
from nx_engine.core import jobs
from nx_engine.core.types import PageRequest
from nx_engine.modules.distill import flow, service

from .conftest import Bench, Make
from .test_first_step import wait


@pytest.fixture
def real(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> Bench:
    for file in (flow, service):
        monkeypatch.setattr(file, "jobs", jobs)
    return bench


def test_from_the_answers_to_the_training(real: Bench, choices: Make) -> None:
    run = real.start(choices(30))
    wait(lambda: real.get(f"/runs/{run['id']}")["training_run_id"], seconds=60)
    now = real.get(f"/runs/{run['id']}")
    assert real.datasets.get_version(now["dataset_version_id"]).row_count == 30
    assert real.training.get_run(now["training_run_id"]).id == now["training_run_id"]
    kinds = {
        job.kind: job.state for job in jobs.find(PageRequest(), project_id=run["project_id"]).items
    }
    assert kinds == {"distill.answer": "succeeded", "distill.dataset": "succeeded"}


def test_pause_and_go_on_ask_for_nothing_twice(real: Bench, choices: Make) -> None:
    asked: list[str] = []
    enough, go_on = threading.Event(), threading.Event()

    def answer(request: GenerateRequest) -> str:
        asked.append(request.messages[-1].content)
        if len(asked) == 10:
            enough.set()
            go_on.wait(30)
        return f"SAMPLE ANSWER to {request.messages[-1].content}"

    real.llm.answer = answer
    run = real.start(choices(30))
    assert enough.wait(30)
    real.post(f"/runs/{run['id']}/pause")
    threading.Timer(1.0, go_on.set).start()
    wait(lambda: real.get(f"/runs/{run['id']}")["state"] == "paused", seconds=30)
    there = real.get(f"/runs/{run['id']}/answers")["there"]
    assert 9 <= there < 30
    real.post(f"/runs/{run['id']}/go-on", {})
    wait(lambda: real.get(f"/runs/{run['id']}")["step"] == "training", seconds=60)
    assert real.get(f"/runs/{run['id']}/answers")["kept"] == 30
    assert len(asked) <= 31, "only the call that was cancelled is made again"

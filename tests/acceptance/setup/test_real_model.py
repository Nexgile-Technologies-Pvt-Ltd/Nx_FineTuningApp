"""Test runs with the real llama.cpp server and the real `serving` and `llm` (#148, "with a tiny
model through the local server"). It says nothing about the quality of any model.

    NX_PACK_TESTS=1 NX_PACK_FOLDER=<folder> uv run pytest <this file> -p no:xdist -s

`serving/tests/real_pack.py` says how to get the folder. The model is a random mini model. With
NX_REAL_MODEL=<folder with safetensors> it is that one, and the test prints what it scored.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.evaluation import AnswerSettings, Evaluation, EvaluationRun, Subject
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.security import Security
from nx_engine.contracts.serving import EndpointState, Serving
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.compute import workstation
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.evaluation.cases import CaseText, GraderConfig, NewCase
from nx_engine.modules.evaluation.service import EvaluationService
from nx_engine.modules.serving.tests.real_pack import NEEDS_PACK, RealPack, make_models

pytestmark = NEEDS_PACK

MODEL = "sample-small"
QUESTIONS = {
    "What is the capital of France? Answer with one word.": "Paris",
    "What is the capital of Japan? Answer with one word.": "Tokyo",
    "What is 2 + 3? Answer with the number only.": "5",
    "How many days does a week have? Answer with the number only.": "7",
    "What colour is the sky on a clear day? Answer with one word.": "Blue",
    "What is the opposite of hot? Answer with one word.": "Cold",
    "In which town is the made-up company Sample Rudolf GmbH? Answer with one word.": "Halle",
    "What is the made-up policy number of Sample Erika? Answer with the number only.": "4711",
}
"""The last two are made up, so no model can know them."""


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"evaluation", "serving"}),
        disable_modules=frozenset({"catalogue", "projects", "registry"}),
    )


@pytest.fixture
def app(client: TestClient, tmp_path: Path) -> Iterator[EvaluationService]:
    pack = RealPack()
    pack.machine = replace(workstation(), gpus=())  # So that llama.cpp is chosen everywhere.
    chosen = os.environ.get("NX_REAL_MODEL")
    folder = Path(chosen) if chosen else make_models(pack, tmp_path / "Modelle ä") / "base"
    security = FakeSecurity()
    security.egress = registry.get(Security).egress  # type: ignore[assignment]
    catalogue = FakeCatalogue([make_model(MODEL, name=folder.name)])
    catalogue.put_local_files(MODEL, folder)
    services = registry.current()
    before = services.get(Compute)
    for contract, stand_in in ((Security, security), (Compute, pack), (Catalogue, catalogue)):
        services.provide(contract, stand_in)
    for made_at_start in (Llm, Serving, Evaluation):  # They still know the others.
        services._instances.pop(made_at_start, None)
    assert pack.require_pack(PackKind.MODEL_SERVER)
    made = cast(EvaluationService, registry.get(Evaluation))
    made.start()
    yield made
    made.stop()
    for program in pack.programs.values():
        program.end()
    services.provide(Compute, before)


def test_a_small_model_is_tested_through_the_local_server(app: EvaluationService) -> None:
    test_set = app.test_sets.create(
        line_id=CLAIMS_LINE_ID,
        name="Sample: general questions",
        cases=[
            NewCase(text=CaseText(question=question, reference=answer), slice="Sample")
            for question, answer in QUESTIONS.items()
        ],
        graders=[GraderConfig(id="same", kind="exact", name="Same text")],
    )
    started = time.monotonic()
    first = finished(app, test_set.id)
    seconds = time.monotonic() - started
    assert first.score is not None
    assert first.score.cases == len(QUESTIONS), first
    # The server was started for this run, and it is gone again.
    states = {it.state for it in registry.get(Serving).endpoints()}
    assert states <= {EndpointState.STOPPED}
    # The same model, version and settings: nothing is asked again.
    again = finished(app, test_set.id)
    assert again.score == first.score
    page = app.reports.cases(first.id, page=PageRequest(limit=50))
    print(f"\n{first.subject.label}: {first.score.passed} of {first.score.cases}, {seconds:.0f} s")
    for case in page.items:
        side = app.reports.case(first.id, case.case_id).sides[0]
        print(f"{side.status.value:<7} {side.answers[0].text!r}")


def finished(app: EvaluationService, test_set_id: str) -> EvaluationRun:
    run = app.run(
        test_set_id,
        Subject.stock_model(MODEL, settings=AnswerSettings(max_output_tokens=24)),
    )
    for _ in range(5000):
        found = app.get_run(run.id)
        if found.state.value in ("succeeded", "failed", "cancelled", "paused"):
            break
        time.sleep(0.1)
    assert found.state.value == "succeeded", found
    return found

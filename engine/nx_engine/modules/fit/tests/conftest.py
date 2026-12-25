"""Fixtures for the tests of `fit`."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue, ModelKind
from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.llm import Llm
from nx_engine.core import registry
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.llm import FakeLlm
from nx_engine.modules.fit.tests.world import (
    HOSTED,
    LOCAL,
    SMALL,
    WATER,
    Here,
    Options,
    ScriptedEvaluation,
    chunks,
    forget,
)


class NoTicker:
    """The app looks at all answers in a thread of its own. In a test that would come at any moment,
    so the tests call `look` themselves."""

    def __init__(self, *_: object) -> None: ...

    def start(self) -> None: ...

    def wake(self) -> None: ...

    def close(self) -> None: ...


@pytest.fixture(autouse=True)
def ticker(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if "ticking" not in request.fixturenames:
        monkeypatch.setattr("nx_engine.modules.fit.service.Ticker", NoTicker)


@pytest.fixture
def ticking() -> None:
    """Ask for it to have that thread after all."""


@pytest.fixture
def options(client: TestClient) -> Options:
    """The module with made-up models on this computer, results by option, and four passages."""
    services = registry.current()
    evaluation = ScriptedEvaluation()
    models = (
        make_model(LOCAL, name="Sample Local 30B", parameters=30_000_000_000),
        make_model(SMALL, name="Sample Small 3B", parameters=3_000_000_000),
        make_model(HOSTED, name="Sample Hosted", kind=ModelKind.HOSTED, parameters=None),
        make_model("sample-unpriced", kind=ModelKind.HOSTED, parameters=None),
    )
    catalogue = Here(models)
    services.provide(Evaluation, evaluation)
    services.provide(Catalogue, catalogue)
    services.provide(
        Curation,
        FakeCuration(
            chunks(WATER, WATER, "Book trains in second class.", "領収書は三十日以内に提出します。")
        ),
    )
    services.provide(Llm, FakeLlm(catalogue, answer=lambda _: "Decide the claim in one word."))
    services.provide(Datasets, FakeDatasets())
    forget()
    return Options(client, evaluation)

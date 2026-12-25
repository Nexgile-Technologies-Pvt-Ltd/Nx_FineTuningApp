"""A workspace in which the other modules are stand-ins, and `compute` starts real processes."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import (
    Compute,
)
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.core import registry
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.fit import FakeFit
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.security import FakeSecurity

from .worker_compute import MODELS, WorkerCompute, catalogue_with_files


@dataclass
class Lab:
    """Everything a test needs to start runs and to look behind them."""

    client: TestClient
    compute: WorkerCompute
    catalogue: FakeCatalogue
    datasets: FakeDatasets
    cost: FakeCost
    projects: FakeProjects
    security: FakeSecurity
    folder: Path
    api: str = "/api/v1/training"
    seen: list[str] = field(default_factory=list)

    def get(self, path: str, **query: str | int) -> Any:
        answer = self.client.get(self.api + path, params=query)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def post(self, path: str, body: object = None, *, status: int = 200) -> Any:
        answer = self.client.post(self.api + path, json=body)
        assert answer.status_code == status, answer.text
        return answer.json()

    def wait(
        self, run_id: str, states: Sequence[str] = ("succeeded", "failed", "cancelled")
    ) -> dict[str, Any]:
        until = time.monotonic() + 60
        while time.monotonic() < until:
            run: dict[str, Any] = self.get(f"/runs/{run_id}")
            if run["state"] in states:
                return run
            time.sleep(0.05)
        raise AssertionError(f"the run is still {run['state']}: {run}")


@pytest.fixture
def lab(client: TestClient, tmp_path: Path) -> Iterator[Lab]:
    made = Lab(
        client=client,
        compute=WorkerCompute(),
        catalogue=catalogue_with_files(tmp_path / "models"),
        datasets=FakeDatasets(),
        cost=FakeCost(),
        projects=FakeProjects(),
        security=FakeSecurity(),
        folder=tmp_path,
    )
    active = registry.current()
    provided: list[tuple[type[Any], Any]] = [
        (Compute, made.compute),
        (Catalogue, made.catalogue),
        (Datasets, made.datasets),
        (Cost, made.cost),
        (Projects, made.projects),
        (Security, made.security),
        (Fit, FakeFit()),
    ]
    for contract, stand_in in provided:
        active.provide(contract, stand_in)
    yield made
    made.compute.stop()


@pytest.fixture
def choices(lab: Lab) -> Callable[..., dict[str, Any]]:
    """What the launch screen sends, for one or more of the made-up models."""
    from nx_engine.fakes.datasets import CHAT_VERSION_ID
    from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

    def make(*models: str, **changes: Any) -> dict[str, Any]:
        return {
            "project_id": CLAIMS_PROJECT_ID,
            "line_id": CLAIMS_LINE_ID,
            "name": "Sample launch",
            "candidates": [{"model_id": model} for model in models or MODELS],
            "stages": [{"method": "sft", "dataset_version_id": CHAT_VERSION_ID}],
        } | changes

    return make

"""A workspace in which the other modules are stand-ins, and `compute` starts real processes."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import nx_engine
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    ComputeRun,
    DoesNotFitError,
    Estimate,
    FitResult,
    Override,
    RunSpec,
    RunState,
    Workload,
)
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.contracts.training import (
    ControlCommand,
    ExitCode,
    RunFolder,
    clear_control,
    write_control,
)
from nx_engine.core import registry
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OTHER_STUDENT_ID, FakeCatalogue, make_model
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.projects import FakeProjects
from nx_engine.fakes.security import FakeSecurity

TINY_ID = "sample/tiny-student"
TINIEST_ID = "sample/tiniest-student"
MODELS = [OPEN_STUDENT_ID, OTHER_STUDENT_ID, TINY_ID]


class WorkerCompute(FakeCompute):
    """Starts a worker process for each run, one after the other, and reads its exit code.

    The runner of `compute` does the same. This one is only as good as the tests need.
    """

    def __init__(self, **options: Any) -> None:
        super().__init__(finish_runs=False, **options)
        self.command: list[str] = [sys.executable, "-m", "nx_engine.fakes.training"]
        self.scenarios: dict[str, str] = {}
        """Model ID to the scenario of the fake worker."""
        self.too_large: set[str] = set()
        self.speed = 100_000.0
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.arguments: dict[str, list[str]] = {}
        self.queue: list[str] = []

    def estimate(self, run_spec: RunSpec | Workload, target_id: str = LOCAL_TARGET_ID) -> Estimate:
        found = super().estimate(run_spec, target_id)
        if not isinstance(run_spec, Workload) and self._model(run_spec) in self.too_large:
            return replace(
                found, fit=FitResult.DOES_NOT_FIT, headline="Needs 40 GB, and 22 GB are free."
            )
        return found

    @staticmethod
    def _model(run_spec: RunSpec) -> str:
        model: Any = run_spec["base_model"]
        return str(model["id"])

    def submit(
        self,
        run_spec: RunSpec,
        target_id: str = LOCAL_TARGET_ID,
        *,
        run_id: str,
        run_dir: Path,
        model_dir: Path,
        override: Override | None = None,
    ) -> ComputeRun:
        estimate = self.estimate(run_spec, target_id)
        if estimate.is_blocked and override is None:
            raise DoesNotFitError(estimate.headline, estimate=estimate)
        super().submit(
            run_spec,
            target_id,
            run_id=run_id,
            run_dir=run_dir,
            model_dir=model_dir,
            override=override or Override(reason="checked above", actor="test"),
        )
        if override is None:
            del self.overrides[run_id]
        arguments = ["--run-dir", str(run_dir), "--model-dir", str(model_dir)]
        if "nx_engine.fakes.training" in self.command:
            scenario = self.scenarios.get(self._model(run_spec), "healthy")
            arguments += ["--scenario", scenario, "--speed", str(self.speed)]
        self.arguments[run_id] = arguments
        self.runs[run_id] = replace(self.runs[run_id], state=RunState.QUEUED, started_at=None)
        self.queue.append(run_id)
        self._next()
        return self.runs[run_id]

    def _next(self) -> None:
        if self.queue and all(p.poll() is not None for p in self.processes.values()):
            run_id = self.queue.pop(0)
            folder = self.runs[run_id].run_dir
            assert folder is not None
            clear_control(RunFolder(folder))
            self.processes[run_id] = subprocess.Popen(
                [*self.command, *self.arguments[run_id]],
                env=os.environ | {"PYTHONPATH": str(Path(nx_engine.__file__).parent.parent)},
                stderr=subprocess.PIPE,
            )
            self.runs[run_id] = replace(
                self.runs[run_id], state=RunState.RUNNING, started_at=datetime.now(UTC)
            )

    def get_run(self, run_id: str) -> ComputeRun:
        for other, process in self.processes.items():
            run = self.runs[other]
            if run.state is RunState.RUNNING and process.poll() is not None:
                states: dict[int, RunState] = {
                    ExitCode.SUCCEEDED: RunState.SUCCEEDED,
                    ExitCode.PAUSED: RunState.PAUSED,
                    ExitCode.CANCELLED: RunState.CANCELLED,
                }
                state = states.get(process.returncode)
                self.runs[other] = replace(
                    run,
                    state=state or RunState.FAILED,
                    ended_at=None if state is RunState.PAUSED else datetime.now(UTC),
                    gpu_seconds=60,
                )
        self._next()
        return super().get_run(run_id)

    def pause(self, run_id: str) -> ComputeRun:
        folder = self.runs[run_id].run_dir
        assert folder is not None
        write_control(RunFolder(folder), ControlCommand.PAUSE)
        return self.runs[run_id]

    def resume(self, run_id: str) -> ComputeRun:
        self.runs[run_id] = replace(self.runs[run_id], state=RunState.QUEUED, ended_at=None)
        self.queue.append(run_id)
        return self.get_run(run_id)

    def cancel(self, run_id: str) -> ComputeRun:
        run = self.runs[run_id]
        if run.state is RunState.RUNNING:
            assert run.run_dir is not None
            write_control(RunFolder(run.run_dir), ControlCommand.CANCEL)
        elif not run.state.is_final:
            self.queue = [other for other in self.queue if other != run_id]
            self.runs[run_id] = replace(run, state=RunState.CANCELLED, ended_at=datetime.now(UTC))
        return self.runs[run_id]

    def stop(self) -> None:
        self.queue.clear()
        for process in self.processes.values():
            process.kill()
            process.wait()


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
    models = [
        *FakeCatalogue().models.values(),
        make_model(TINY_ID, name="Sample Tiny Student", parameters=1_000_000),
        make_model(TINIEST_ID, name="Sample Tiniest Student", parameters=100_000),
    ]
    made = Lab(
        client=client,
        compute=WorkerCompute(),
        catalogue=FakeCatalogue(models),
        datasets=FakeDatasets(),
        cost=FakeCost(),
        projects=FakeProjects(),
        security=FakeSecurity(),
        folder=tmp_path,
    )
    for model in models:
        folder = tmp_path / "models" / model.id.replace("/", "--")
        folder.mkdir(parents=True)
        (folder / "model.safetensors").write_bytes(b"sample")
        made.catalogue.put_local_files(model.id, folder)
    active = registry.current()
    provided: list[tuple[type[Any], Any]] = [
        (Compute, made.compute),
        (Catalogue, made.catalogue),
        (Datasets, made.datasets),
        (Cost, made.cost),
        (Projects, made.projects),
        (Security, made.security),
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

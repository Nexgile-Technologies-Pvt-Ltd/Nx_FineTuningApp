"""A training run that reaches its budget: a checkpoint first, then it stops and says why (FIN-2, #70).

The ledger and the module `training` are the real ones, and the run is a process of its own. The worker,
its model and all amounts are made up, so this needs no GPU.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

import nx_engine
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    ComputeRun,
    Estimate,
    Override,
    RunSpec,
    RunState,
    Workload,
)
from nx_engine.contracts.cost import (
    Budget,
    BudgetScope,
    Cost,
    CostFilter,
    CostSource,
    SourceKind,
    Spending,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.training import (
    ControlCommand,
    EventReader,
    ExitCode,
    RunFolder,
    Training,
    write_control,
)
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.datasets import CHAT_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

API = "/api/v1/training"
MODEL = "sample/tiny-student"


class OneRun(FakeCompute):
    """Starts the made-up worker as a process. The estimate says 0.10 USD for 100 seconds."""

    def __init__(self) -> None:
        super().__init__(finish_runs=False)
        self.process: subprocess.Popen[bytes] | None = None

    def estimate(self, run_spec: RunSpec | Workload, target_id: str = LOCAL_TARGET_ID) -> Estimate:
        found = super().estimate(run_spec, target_id)
        return replace(
            found,
            time=replace(found.time, high_seconds=100),
            cost=replace(found.cost, high_micros=100_000),
        )

    def submit(
        self,
        run_spec: RunSpec,
        target_id: str = LOCAL_TARGET_ID,
        *,
        run_id: str,
        run_dir: Path,
        model_dir: Path,
        teacher_dirs: Sequence[Path] = (),
        override: Override | None = None,
    ) -> ComputeRun:
        run = super().submit(
            run_spec,
            target_id,
            run_id=run_id,
            run_dir=run_dir,
            model_dir=model_dir,
            teacher_dirs=teacher_dirs,
            override=override,
        )
        worker = [sys.executable, "-m", "nx_engine.fakes.training", "--scenario", "healthy"]
        folders = ["--run-dir", str(run_dir), "--model-dir", str(model_dir)]
        path = str(Path(nx_engine.__file__).parent.parent)
        self.process = subprocess.Popen(
            [*worker, *folders, "--speed", "100"], env=os.environ | {"PYTHONPATH": path}
        )
        return run

    def get_run(self, run_id: str) -> ComputeRun:
        run = super().get_run(run_id)
        code = self.process.poll() if self.process else None
        if run.state is RunState.RUNNING and code is not None:
            paused = code == ExitCode.PAUSED
            events = EventReader(RunFolder(cast(Path, run.run_dir)).events).read()
            run = self.runs[run_id] = replace(
                run,
                state=RunState.PAUSED if paused else RunState.FAILED,
                gpu_seconds=round(events[-1].elapsed_s),
            )
        return run

    def pause(self, run_id: str) -> ComputeRun:
        run = self.runs[run_id]
        write_control(RunFolder(cast(Path, run.run_dir)), ControlCommand.PAUSE)
        return run


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"cost", "training"}),
        disable_modules=frozenset({"catalogue", "compute", "datasets", "fit", "projects"}),
    )


@pytest.fixture
def compute(client: TestClient, tmp_path: Path) -> Iterator[OneRun]:
    files = tmp_path / "model"
    files.mkdir()
    (files / "model.safetensors").write_bytes(b"sample")
    catalogue = FakeCatalogue([make_model(MODEL, name="Sample Student", parameters=1_000_000)])
    catalogue.put_local_files(MODEL, files)
    made = OneRun()
    registry.current().provide(Catalogue, catalogue)
    registry.current().provide(Compute, made)
    yield made
    if made.process:
        made.process.kill()
        made.process.wait()


def until[T](look: Callable[[], T | None]) -> T:
    end = time.monotonic() + 60
    while time.monotonic() < end:
        if found := look():
            return found
        time.sleep(0.05)
    raise AssertionError("nothing happened for a minute")


def test_a_run_saves_a_checkpoint_and_stops_when_its_budget_is_used_up(
    client: TestClient, compute: OneRun
) -> None:
    ledger = registry.get(Cost)
    assert registry.current().source("cost") == registry.current().source("training") == "real"
    ledger.set_budget(
        Budget(
            name="Sample budget",
            scope=BudgetScope.PROJECT,
            scope_id=CLAIMS_PROJECT_ID,
            spending=Spending.TRAINING,
            limit=Money.from_decimal("0.50", "USD"),
        )
    )
    choices = {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "name": "Sample launch",
        "candidates": [{"model_id": MODEL}],
        "stages": [{"method": "sft", "dataset_version_id": CHAT_VERSION_ID}],
    }

    def ask(method: str, path: str, body: object = None) -> Any:
        answer = client.request(method, API + path, json=body)
        assert answer.status_code < 300, answer.text
        return answer.json()

    [candidate] = ask("POST", "/plan", choices)["candidates"]
    launch = {"choices": choices, "confirmed": [candidate["digest"]]}
    run = f"/runs/{ask('POST', '/launches', launch)['runs'][0]['id']}"

    def events(kind: str) -> list[dict[str, Any]]:
        return [one for one in ask("GET", f"{run}/events")["events"] if one["type"] == kind]

    until(lambda: events("step"))
    # The run takes longer than its estimate. The next ten minutes would cost 0.60 USD.
    cast(Any, registry.get(Training)).look_after_runs()

    def ended() -> dict[str, Any] | None:
        now = ask("GET", run)
        return now if now["state"] not in ("queued", "running") else None

    now = until(ended)
    assert now["state"] == "paused"
    assert "because its budget has no more room" in now["reason"]
    assert "Sample budget" in now["reason"]
    assert now["next_step"]
    assert events("checkpoint")
    assert ask("GET", f"{run}/checkpoints")["checkpoints"]
    # what it used is in the ledger, and nothing is held any more
    run_id = run.rsplit("/", 1)[-1]
    [spent] = ledger.entries(CostFilter(job_id=run_id)).items
    assert spent.entry.source == CostSource(SourceKind.JOB, run_id)  # the page that a click opens
    [(_, budget)] = ledger.budgets(BudgetScope.PROJECT, CLAIMS_PROJECT_ID)
    assert (budget.held.total_picos, budget.open_entries) == (0, 0)

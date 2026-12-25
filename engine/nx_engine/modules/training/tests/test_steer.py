"""Pause, resume and fork, and the budget of a run that takes longer than planned."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from nx_engine.contracts.compute import price_name
from nx_engine.contracts.cost import THIS_COMPUTER, Budget, BudgetScope, CostFilter, Spending
from nx_engine.contracts.pricing import GpuUsage, Money
from nx_engine.contracts.security import AuditFilter
from nx_engine.contracts.training import RUN_FINISHED, RunInputs, load_run_file
from nx_engine.core import events
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from ..forks import checkpoint_folder
from ..locks import LOCKED, checkpoint_state
from ..service import service
from .conftest import Lab
from .test_launch import start
from .worker_compute import TINY_ID

Make = Callable[..., dict[str, Any]]


def begin(lab: Lab, choices: Make, *models: str, **changes: Any) -> dict[str, Any]:
    run: dict[str, Any] = start(lab, choices(*(models or (TINY_ID,)), **changes))["runs"][0]
    return run


def steps(lab: Lab, run_id: str) -> list[int]:
    found = lab.get(f"/runs/{run_id}/events")["events"]
    return [event["step"] for event in found if event["type"] == "step"]


def paused(lab: Lab, choices: Make, *models: str) -> dict[str, Any]:
    """A run that a user paused after some steps."""
    lab.compute.speed = 300.0
    run = begin(lab, choices, *models)
    while len(steps(lab, run["id"])) < 8:
        time.sleep(0.02)
    lab.post(f"/runs/{run['id']}/pause")
    now = lab.wait(run["id"], ["paused", "failed", "succeeded"])
    assert now["state"] == "paused"
    lab.compute.speed = 100_000.0
    return now


def refused(lab: Lab, path: str, body: object = None) -> tuple[str, str]:
    answer = lab.client.post(lab.api + path, json=body)
    assert answer.status_code >= 400, answer.text
    problem = answer.json()
    assert problem["next_step"]
    return problem["code"], problem["detail"]


def paid_seconds(lab: Lab, run_id: str) -> list[int]:
    page = lab.cost.entries(CostFilter())
    return [
        line.entry.usage.gpu_seconds
        for line in page.items
        if line.entry.scope.job_id == run_id and isinstance(line.entry.usage, GpuUsage)
    ]


def held(lab: Lab) -> int:
    return sum(one.amount.micros for one in lab.cost._held.values() if not one.free)


# Pause and resume


def test_a_run_goes_on_after_a_pause_and_pays_for_each_part(lab: Lab, choices: Make) -> None:
    run = paused(lab, choices)
    first = paid_seconds(lab, run["id"])
    assert len(first) == 1
    assert held(lab) == 0, "a paused run holds no money"
    lab.post(f"/runs/{run['id']}/resume")
    ended = lab.wait(run["id"])
    assert ended["state"] == "succeeded"
    done = steps(lab, run["id"])
    assert done == list(range(1, 61)), "no step is missing, and none came twice"
    assert held(lab) == 0
    second = paid_seconds(lab, run["id"])
    assert second[0] == first[0]
    whole = lab.get(f"/runs/{run['id']}/events")["events"][-1]["elapsed_s"]
    assert sum(second) == round(whole)
    # The price book knows the GPU of this computer by its short name (#14, dev223).
    [gpu] = lab.compute.targets()[0].gpus
    items = {
        (line.entry.item, line.entry.path)
        for line in lab.cost.entries(CostFilter()).items
        if line.entry.scope.job_id == run["id"]
    }
    assert items == {(price_name(gpu), THIS_COMPUTER)}
    actions = [
        entry.action
        for entry in lab.security.audit.search(AuditFilter(object_id=run["id"])).entries
    ]
    assert actions[::-1] == [
        "training.run_started",
        "training.run_paused",
        "training.run_resumed",
        "training.run_ended",
    ]


def test_a_run_cannot_go_on_without_its_model(lab: Lab, choices: Make) -> None:
    run = paused(lab, choices)
    lab.catalogue._folders.pop(TINY_ID)
    code, detail = refused(lab, f"/runs/{run['id']}/resume")
    assert code.startswith("catalogue.")
    assert detail
    assert lab.get(f"/runs/{run['id']}")["state"] == "paused", "it can go on later"


def test_a_run_cannot_go_on_when_its_dataset_is_gone(lab: Lab, choices: Make) -> None:
    run = paused(lab, choices)
    kept = lab.datasets.versions.pop(CHAT_VERSION_ID)
    code, _ = refused(lab, f"/runs/{run['id']}/resume")
    assert code.startswith("datasets.")
    lab.datasets.versions[CHAT_VERSION_ID] = kept
    lab.post(f"/runs/{run['id']}/resume")
    assert lab.wait(run["id"])["state"] == "succeeded"


def test_a_run_that_never_began_has_nothing_to_go_on_from(lab: Lab, choices: Make) -> None:
    lab.compute.too_large.add(TINY_ID)
    body = choices(TINY_ID)
    file = lab.post("/plan", body)["candidates"][0]["run_file"]
    new = {"project_id": CLAIMS_PROJECT_ID, "line_id": CLAIMS_LINE_ID, "run_file": file}
    refused(lab, "/runs/from-file", new)
    run = lab.get("/runs", line_id=CLAIMS_LINE_ID)[0]
    assert run["state"] == "failed"
    code, detail = refused(lab, f"/runs/{run['id']}/resume")
    assert code == "training.wrong_state"
    assert "never began" in detail


def test_others_hear_when_a_run_ended(lab: Lab, choices: Make) -> None:
    heard: list[dict[str, Any]] = []
    stop = events.subscribe(RUN_FINISHED, lambda group: heard.extend(one.data for one in group))
    run = lab.wait(begin(lab, choices)["id"])
    until = time.monotonic() + 5
    while not heard and time.monotonic() < until:
        time.sleep(0.02)
    stop()
    assert heard == [
        {
            "run_id": run["id"],
            "line_id": CLAIMS_LINE_ID,
            "project_id": CLAIMS_PROJECT_ID,
            "state": "succeeded",
        }
    ]


# Forks


@pytest.fixture
def parent(lab: Lab, choices: Make) -> dict[str, Any]:
    run = lab.wait(begin(lab, choices)["id"])
    assert run["state"] == "succeeded"
    return run


def test_a_fork_records_its_parent_and_what_changed(lab: Lab, parent: dict[str, Any]) -> None:
    offer = lab.get(f"/runs/{parent['id']}/checkpoints")
    assert [one["step"] for one in offer["checkpoints"]][:2] == [60, 54]
    assert sum(one["best"] for one in offer["checkpoints"]) == 1
    assert offer["stages"][0]["epochs"] == 3.0
    changes = {"stages[0].settings.learning_rate": 1e-4, "stages[0].settings.epochs": 5}
    fork = lab.post(f"/runs/{parent['id']}/fork", {"step": 30, "changes": changes}, status=201)
    assert fork["parent_run_id"] == parent["id"]
    assert fork["parent_step"] == 30
    assert fork["changes"] == {
        "stages[0].settings.learning_rate": [2e-4, 1e-4],
        "stages[0].settings.epochs": [3.0, 5.0],
    }
    assert fork["name"] == f"{parent['name']}, from step 30"
    assert fork["repeats_run_id"] is None
    ended = lab.wait(fork["id"])
    assert ended["state"] == "succeeded"
    assert steps(lab, fork["id"]) == list(range(31, 101)), "more epochs, more steps"
    record = lab.get(f"/runs/{fork['id']}/record")
    assert record["parent"]["run_id"] == parent["id"]
    assert record["parent"]["checkpoint_step"] == 30
    assert record["parent"]["changes"] == fork["changes"]
    folder = service().folder(fork["id"])
    inputs = RunInputs.model_validate_json(folder.inputs.read_bytes())
    assert inputs.start_checkpoint == "checkpoints/stage-0/checkpoint-30"
    files = service().files_of_project(CLAIMS_PROJECT_ID)
    state = checkpoint_state(files, folder.resolve(inputs.start_checkpoint))
    assert state is not None
    assert state.run_id == parent["id"], "the copy still says who made it"
    file = load_run_file(service().run_file(fork["id"]))
    assert file.stages[0].settings.epochs == 5
    entry = lab.security.audit.search(AuditFilter(object_id=fork["id"])).entries[-1]
    assert entry.details["parent_run_id"] == parent["id"]


def test_a_cancelled_run_can_go_on_as_a_fork(lab: Lab, choices: Make) -> None:
    run = paused(lab, choices)
    lab.post(f"/runs/{run['id']}/cancel")
    assert lab.wait(run["id"])["state"] == "cancelled"
    newest = lab.get(f"/runs/{run['id']}/checkpoints")["checkpoints"][0]["step"]
    fork = lab.post(f"/runs/{run['id']}/fork", {"step": newest}, status=201)
    assert fork["changes"] == {}
    assert lab.wait(fork["id"])["state"] == "succeeded"
    assert steps(lab, fork["id"])[0] == newest + 1


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("adapter.rank", 32, "from 16 to 32, because the weights in the checkpoint"),
        ("adapter.target_modules", ["q_proj"], "the weights in the checkpoint"),
        ("precision.weights_bits", 4, "the weights in the checkpoint"),
        ("base_model.id", OPEN_STUDENT_ID, "the weights in the checkpoint"),
        ("stages[0].settings.batch_size", 4, "in the middle of the rows"),
        ("stages[0].settings.max_length", 1024, "in the middle of the rows"),
        ("stages[0].dataset.version_id", PREFERENCE_VERSION_ID, "in the middle of the rows"),
        ("seed", 7, "in the middle of the rows"),
        ("target.kind", "local_cpu", "a fork runs where its checkpoint is"),
    ],
)
def test_a_change_that_does_not_fit_the_checkpoint_is_refused(
    lab: Lab, parent: dict[str, Any], field: str, value: Any, reason: str
) -> None:
    body = {"step": 30, "changes": {field: value}}
    code, detail = refused(lab, f"/runs/{parent['id']}/fork", body)
    assert code == "training.fork_does_not_fit"
    assert field in detail
    assert reason in detail
    assert len(lab.get("/runs", line_id=CLAIMS_LINE_ID)) == 1, "nothing was started"


def test_a_fork_with_wrong_values_or_nothing_to_do(lab: Lab, parent: dict[str, Any]) -> None:
    path = f"/runs/{parent['id']}/fork"
    for field in ("stages[0].settings.speed", "stages[4].settings.epochs", "adapter", "", "a b"):
        code, detail = refused(lab, path, {"step": 30, "changes": {field: 3}})
        assert code == "training.run_file_invalid", field
        assert detail
    wrong = {"stages[0].settings.learning_rate": -1}
    code, detail = refused(lab, path, {"step": 30, "changes": wrong})
    assert code == "training.run_file_invalid"
    assert "stages[0].settings.learning_rate" in detail
    fewer = {"stages[0].settings.max_steps": 30}
    code, detail = refused(lab, path, {"step": 30, "changes": fewer})
    assert code == "training.fork_has_no_steps"
    assert "ends at step 30" in detail


def test_a_checkpoint_that_is_gone_or_damaged_starts_no_fork(
    lab: Lab, parent: dict[str, Any]
) -> None:
    path = f"/runs/{parent['id']}/fork"
    assert refused(lab, path, {"step": 31})[0] == "training.checkpoint_not_found"
    folder = checkpoint_folder(service().folder(parent["id"]), 0, 30)
    damaged = next(folder.glob(f"*{LOCKED}"))  # The parent has ended.
    damaged.write_bytes(damaged.read_bytes()[:-1])
    assert refused(lab, path, {"step": 30})[0] == "training.checkpoint_damaged"
    assert len(lab.get("/runs", line_id=CLAIMS_LINE_ID)) == 1


def test_a_full_disk_stops_a_fork_with_the_space_it_needs(
    lab: Lab, parent: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    usage = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage(path)._replace(free=10))
    code, detail = refused(lab, f"/runs/{parent['id']}/fork", {"step": 30})
    assert code == "training.disk_full"
    assert "needs 1 MB" in detail


def test_a_fork_that_needs_too_much_memory_waits_for_a_reason(
    lab: Lab, parent: dict[str, Any]
) -> None:
    lab.compute.too_large.add(TINY_ID)
    body = {"step": 30, "changes": {"stages[0].settings.gradient_checkpointing": False}}
    code, detail = refused(lab, f"/runs/{parent['id']}/fork", body)
    assert code == "compute.does_not_fit"
    assert "40 GB" in detail
    assert len(lab.get("/runs", line_id=CLAIMS_LINE_ID)) == 1
    body["override_reason"] = "Sample: other programs are closed now"
    fork = lab.post(f"/runs/{parent['id']}/fork", body, status=201)
    assert lab.wait(fork["id"])["state"] == "succeeded"
    assert lab.compute.overrides[fork["id"]].reason.startswith("Sample: other programs")


# The budget during a run


def limit(lab: Lab, dollars: str, reason: str = "") -> None:
    lab.cost.set_budget(
        Budget(
            name="Sample budget",
            scope=BudgetScope.PROJECT,
            scope_id=CLAIMS_PROJECT_ID,
            spending=Spending.TRAINING,
            limit=Money.from_decimal(dollars, "USD"),
        ),
        reason=reason,
    )


def test_a_run_that_takes_longer_holds_more_money(lab: Lab, choices: Make) -> None:
    # 0.10 USD for 100 seconds. The run of the stand-in takes more than 300.
    lab.compute.planned = (100, 100_000)
    lab.compute.speed = 100.0
    run = begin(lab, choices)
    assert held(lab) == 100_000
    while not steps(lab, run["id"]):
        time.sleep(0.02)
    service().look_after_runs()
    # The next part is what ten minutes cost.
    assert held(lab) == 700_000
    service().look_after_runs()
    assert held(lab) == 700_000, "that is enough for now"
    lab.post(f"/runs/{run['id']}/cancel")
    lab.wait(run["id"])
    assert held(lab) == 0


def test_a_run_whose_budget_is_used_up_is_saved_and_paused(lab: Lab, choices: Make) -> None:
    limit(lab, "0.50")
    lab.compute.planned = (100, 100_000)
    lab.compute.speed = 100.0
    run = begin(lab, choices)
    while not steps(lab, run["id"]):
        time.sleep(0.02)
    service().look_after_runs()
    now = lab.wait(run["id"], ["paused", "failed", "succeeded"])
    assert now["state"] == "paused"
    assert now["code"] == "budget"
    assert "saved and paused, because its budget has no more room" in now["reason"]
    assert "Sample budget" in now["reason"]
    assert now["next_step"].endswith("Then resume the run.")
    assert lab.get(f"/runs/{run['id']}")["reason"] == now["reason"], "it stays"
    assert held(lab) == 0

    # Nothing changed, so it does not go on either.
    limit(lab, "0.01", reason="Sample: a lower limit")
    code, _ = refused(lab, f"/runs/{run['id']}/resume")
    assert code.startswith("cost.")
    limit(lab, "50", reason="Sample: more money")
    lab.compute.speed = 100_000.0
    assert lab.post(f"/runs/{run['id']}/resume")["code"] is None
    assert lab.wait(run["id"])["state"] == "succeeded"


def test_after_a_restart_of_the_engine_the_money_is_held_again(lab: Lab, choices: Make) -> None:
    lab.compute.speed = 20.0
    run = begin(lab, choices)
    lab.cost._held.clear()  # The ledger forgets what was held when the engine ends.
    lab.cost._by_key.clear()
    service()._held_here.clear()
    service().look_after_runs()
    assert held(lab) == 2_000_000
    lab.post(f"/runs/{run['id']}/cancel")
    lab.wait(run["id"])
    assert held(lab) == 0

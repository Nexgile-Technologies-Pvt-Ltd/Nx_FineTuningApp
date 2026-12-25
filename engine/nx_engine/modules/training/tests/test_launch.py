"""From the choices on the screen to runs that ended."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import sqlalchemy as sa

from nx_engine.contracts.catalogue import Catalogue, ModelKind
from nx_engine.contracts.compute import PackKind, RunState, price_name
from nx_engine.contracts.cost import THIS_COMPUTER, Budget, BudgetScope, Spending
from nx_engine.contracts.datasets import DatasetVersion
from nx_engine.contracts.fit import RunKind
from nx_engine.contracts.pricing import GpuPrice, Money, Pricing, PurchasePath
from nx_engine.contracts.projects import LineAction, Stage, StageState
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.security import AuditFilter
from nx_engine.contracts.training import EventReader, RunFolder, load_run_file
from nx_engine.core import artifacts, db, host, licence, registry
from nx_engine.core.disks import DiskFullError
from nx_engine.fakes.catalogue import (
    LOCKED_TEACHER_ID,
    OPEN_STUDENT_ID,
    OTHER_STUDENT_ID,
    UNKNOWN_TERMS_ID,
    make_model,
)
from nx_engine.fakes.datasets import CHAT_VERSION_ID, DRAFT_VERSION_ID, PREFERENCE_VERSION_ID
from nx_engine.fakes.fit import BLOCKED_LINE_ID, FakeFit
from nx_engine.fakes.pricing import FakePricing
from nx_engine.fakes.projects import ARCHIVED_LINE_ID, CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from ..line import RUN_FILES, TrainingOfALine
from ..models import RunRow
from ..service import service
from .conftest import Lab
from .worker_compute import TINIEST_ID, TINY_ID

Make = Callable[..., dict[str, Any]]


def digests(plan: dict[str, Any]) -> list[str]:
    return [c["digest"] for c in plan["candidates"] if c["can_start"]]


def start(lab: Lab, choices: dict[str, Any]) -> dict[str, Any]:
    plan = lab.post("/plan", choices)
    launch: dict[str, Any] = lab.post(
        "/launches", {"choices": choices, "confirmed": digests(plan)}, status=201
    )
    return launch


def test_one_launch_starts_three_runs_on_the_same_data(lab: Lab, choices: Make) -> None:
    body = choices()
    plan = lab.post("/plan", body)
    assert [c["order"] for c in plan["candidates"]] == [1, 2, 3]
    assert plan["candidates"][0]["headline"], "the estimate comes first"
    assert plan["at_the_same_time"] == 1
    # One GPU: the times add up. The stand-in says 1,800 to 3,600 seconds for each.
    assert (plan["low_seconds"], plan["high_seconds"]) == (5400, 10800)
    assert lab.get("/runs", line_id=CLAIMS_LINE_ID) == [], "a plan starts nothing"

    launch = lab.post("/launches", {"choices": body, "confirmed": digests(plan)}, status=201)
    assert len(launch["runs"]) == 3
    assert {tuple(run["dataset_version_ids"]) for run in launch["runs"]} == {(CHAT_VERSION_ID,)}
    for run in launch["runs"]:
        ended = lab.wait(run["id"])
        assert ended["state"] == "succeeded", ended
        assert ended["sample"], "the rows are made up, and the screen has to say so"

    detail = lab.get(f"/launches/{launch['id']}")
    assert [result["best_step"] for result in detail["results"]] == [42, 42, 42]
    assert all(result["cut_rows"] == 3 for result in detail["results"])
    assert detail["common_cause"] is None
    assert [view["id"] for view in lab.get("/launches", line_id=CLAIMS_LINE_ID)] == [launch["id"]]


def test_the_events_are_those_of_the_file(lab: Lab, choices: Make) -> None:
    run = start(lab, choices(TINY_ID))["runs"][0]
    seen: list[dict[str, Any]] = []
    while True:
        part = lab.get(f"/runs/{run['id']}/events", after=seen[-1]["seq"] if seen else 0)
        seen += part["events"]
        if part["state"] == "succeeded" and not part["events"]:
            break
    folder = RunFolder(host.runs_dir() / run["id"])
    written = [
        event.model_dump(mode="json", by_alias=True) for event in EventReader(folder.events).read()
    ]
    assert seen == written
    assert [event["seq"] for event in seen] == list(range(1, len(seen) + 1))


def test_one_failed_candidate_does_not_stop_the_others(lab: Lab, choices: Make) -> None:
    lab.compute.scenarios = {OPEN_STUDENT_ID: "out_of_memory", OTHER_STUDENT_ID: "crashed"}
    launch = start(lab, choices())
    ended = [lab.wait(run["id"]) for run in launch["runs"]]
    assert [run["state"] for run in ended] == ["failed", "failed", "succeeded"]
    assert ended[0]["code"] == "out_of_memory"
    assert "batch size" in ended[0]["next_step"]
    assert ended[1]["code"] == "crashed"
    assert ended[1]["reason"] and ended[1]["next_step"]
    assert lab.get(f"/launches/{launch['id']}")["common_cause"] is None


def test_the_common_cause_is_named_when_all_fail(lab: Lab, choices: Make) -> None:
    lab.compute.scenarios = dict.fromkeys(
        (OPEN_STUDENT_ID, OTHER_STUDENT_ID, TINY_ID), "out_of_memory"
    )
    launch = start(lab, choices())
    for run in launch["runs"]:
        lab.wait(run["id"])
    cause = lab.get(f"/launches/{launch['id']}")["common_cause"]
    assert cause["code"] == "out_of_memory"
    assert "All 3 candidates" in cause["detail"]


def test_a_candidate_that_does_not_fit_is_blocked_and_the_others_go_on(
    lab: Lab, choices: Make
) -> None:
    lab.compute.too_large = {OTHER_STUDENT_ID}
    body = choices()
    plan = lab.post("/plan", body)
    blocked = plan["candidates"][1]
    assert not blocked["can_start"]
    assert blocked["can_override"]
    assert blocked["problems"][0]["code"] == "compute.does_not_fit"
    assert [c["order"] for c in plan["candidates"]] == [1, None, 2]
    launch = start(lab, body)
    assert [run["model_id"] for run in launch["runs"]] == [OPEN_STUDENT_ID, TINY_ID]
    assert launch["left_out"][0]["model_id"] == OTHER_STUDENT_ID
    assert launch["left_out"][0]["code"] == "compute.does_not_fit"

    # With a reason it starts anyway, and `compute` gets the reason.
    body["candidates"][1]["override_reason"] = "Sample: other programs will be closed."
    launch = start(lab, body)
    assert len(launch["runs"]) == 3
    run = launch["runs"][1]
    assert lab.compute.overrides[run["id"]].reason.startswith("Sample: other programs")


def test_the_budget_is_enough_for_two_of_three(lab: Lab, choices: Make) -> None:
    lab.cost.set_budget(
        Budget(
            name="Sample budget",
            scope=BudgetScope.PROJECT,
            scope_id=CLAIMS_PROJECT_ID,
            spending=Spending.TRAINING,
            limit=Money.from_decimal("5", "USD"),
        )
    )
    body = choices()
    plan = lab.post("/plan", body)  # the stand-in says at most 2 USD for each
    assert plan["budget"]["enough_for"] == 2
    assert plan["budget"]["of"] == 3
    assert plan["budget"]["detail"]
    launch = start(lab, body)
    assert [run["state"] == "failed" for run in launch["runs"]] == [False, False, True]
    refused = launch["runs"][2]
    assert refused["code"].startswith("cost.")
    assert refused["next_step"]


def test_a_model_that_the_licence_forbids_does_not_start(lab: Lab, choices: Make) -> None:
    plan = lab.post("/plan", choices(LOCKED_TEACHER_ID, TINY_ID))
    assert not plan["candidates"][0]["can_start"]
    assert plan["candidates"][0]["problems"][0]["code"].startswith("catalogue.")

    # Blocked between the plan and the start: the last check happens at the start.
    body = choices(TINY_ID)
    confirmed = digests(lab.post("/plan", body))
    lab.catalogue.block(TINY_ID)
    lab.post("/launches", {"choices": body, "confirmed": confirmed}, status=422)
    assert lab.compute.runs == {}


def test_a_plan_that_changed_must_be_confirmed_again(lab: Lab, choices: Make) -> None:
    body = choices(TINY_ID)
    answer = lab.client.post(
        lab.api + "/launches", json={"choices": body, "confirmed": ["sha256:" + "0" * 64]}
    )
    assert answer.status_code == 409
    assert answer.json()["code"] == "training.plan_conflict"
    assert lab.compute.runs == {}


def test_a_draft_or_an_archived_line_starts_nothing(lab: Lab, choices: Make) -> None:
    body = choices(stages=[{"method": "sft", "dataset_version_id": DRAFT_VERSION_ID}])
    answer = lab.client.post(lab.api + "/plan", json=body)
    assert answer.status_code == 409
    assert answer.json()["next_step"]

    body = choices(TINY_ID, line_id=ARCHIVED_LINE_ID)
    plan = lab.post("/plan", body)
    answer = lab.client.post(
        lab.api + "/launches", json={"choices": body, "confirmed": digests(plan)}
    )
    assert answer.json()["code"] == "projects.line_archived"
    assert lab.compute.runs == {}


def test_rows_of_the_wrong_kind_are_refused(lab: Lab, choices: Make) -> None:
    body = choices(TINY_ID, stages=[{"dataset_version_id": PREFERENCE_VERSION_ID}])
    plan = lab.post("/plan", body)
    assert plan["candidates"][0]["problems"][0]["code"] == "training.dataset_wrong_kind"


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"seeed": 1}, "seeed"),
        ({"adapter": {"rank": 0}}, "adapter.rank"),
        ({"candidates": []}, "candidates"),
        ({"candidates": [{"model_id": TINY_ID}] * 2}, "candidates[1]"),
        ({"candidates": [{"model_id": f"m{i}"} for i in range(6)]}, "candidates"),
    ],
)
def test_wrong_choices_name_the_field(
    lab: Lab, choices: Make, change: dict[str, Any], field: str
) -> None:
    answer = lab.client.post(lab.api + "/plan", json=choices() | change)
    assert answer.status_code == 422
    assert field in answer.json()["detail"]


def test_the_options_say_what_can_be_chosen_and_why_not(lab: Lab) -> None:
    lab.catalogue._folders.pop(OTHER_STUDENT_ID)
    options = lab.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    models = {model["id"]: model for model in options["models"]}
    assert LOCKED_TEACHER_ID not in models, "a hosted model has no weights to tune"
    assert models[UNKNOWN_TERMS_ID]["blocked_reason"]
    assert not models[OTHER_STUDENT_ID]["here"]
    # Models that are here come first, then the largest one.
    assert options["suggested"] == [OPEN_STUDENT_ID, TINY_ID, TINIEST_ID]
    versions = {version["version_id"]: version for version in options["datasets"]}
    assert versions[CHAT_VERSION_ID]["blocked_reason"] is None
    assert "draft" in versions[DRAFT_VERSION_ID]["blocked_reason"]
    assert options["recommendation"]["stages"][0]["epochs"] == 3
    assert options["targets"][0]["id"] == "local"


def test_an_imported_model_can_be_chosen(lab: Lab, tmp_path: Path) -> None:
    """A computer without a network gets its models only this way (#205)."""
    imported = make_model("sample-imported", name="Sample imported", kind=ModelKind.IMPORTED)
    hosted = make_model("sample-hosted", kind=ModelKind.HOSTED)
    for model in (imported, hosted):
        lab.catalogue.models[model.id] = model
    place = tmp_path / "imported"
    place.mkdir()
    (place / "model.safetensors").write_bytes(b"sample")
    lab.catalogue.put_local_files(imported.id, place)
    options = lab.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    models = {model["id"]: model for model in options["models"]}
    assert models[imported.id]["here"] and models[imported.id]["blocked_reason"] is None
    assert hosted.id not in models


def test_a_no_of_the_fit_check_stops_the_launch(lab: Lab, choices: Make) -> None:
    body = choices(TINY_ID) | {"line_id": BLOCKED_LINE_ID}
    plan = lab.post("/plan", body)
    assert plan["candidates"][0]["can_start"] and not plan["can_start"]
    assert plan["blocked"]["code"] == "fit.verdict_is_no"
    assert plan["blocked"]["detail"] and plan["blocked"]["next_step"]
    confirmed = {"choices": body, "confirmed": digests(plan)}
    refused = lab.post("/launches", confirmed, status=403)
    assert refused["code"] == "fit.verdict_is_no"
    assert lab.get("/runs", line_id=BLOCKED_LINE_ID) == []


ENDED = licence.Licence(
    id="sample-licence",
    customer="Sample customer",
    issued_on=date(2026, 1, 1),
    ends_on=date(2026, 12, 1),
)
"""A made-up licence of a team server that ended."""


def test_no_new_training_starts_after_the_licence_of_the_server_ended(
    lab: Lab, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    def ended() -> None:
        raise licence.LicenceEndedError(ENDED, date(2026, 12, 25))

    monkeypatch.setattr(licence, "need", ended)
    body = choices(TINY_ID)
    plan = lab.post("/plan", body)
    assert not plan["can_start"]
    assert plan["blocked"]["code"] == "core.licence_ended"
    assert "Models that are there go on answering" in plan["blocked"]["detail"]
    refused = lab.post("/launches", {"choices": body, "confirmed": digests(plan)}, status=403)
    assert refused["code"] == "core.licence_ended"
    assert lab.get("/runs", line_id=CLAIMS_LINE_ID) == [], "nothing was started"


def test_a_run_that_waited_past_the_end_of_the_licence_does_not_start(
    lab: Lab, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    def need() -> None:
        # The plan and the click were still in time. The hand-over to compute, after a wait
        # for the download, is not.
        if sys._getframe(1).f_code.co_name == "_hand_over":
            raise licence.LicenceEndedError(ENDED, date(2026, 12, 25))

    body = choices(TINY_ID)
    plan = lab.post("/plan", body)
    monkeypatch.setattr(licence, "need", need)
    [run] = lab.post("/launches", {"choices": body, "confirmed": digests(plan)}, status=201)["runs"]
    ended = lab.wait(run["id"])
    assert (ended["state"], ended["code"]) == ("failed", "core.licence_ended")
    assert run["id"] not in lab.compute.runs, "compute never got it"


def test_the_plan_says_when_the_add_on_pack_for_training_is_not_installed(
    lab: Lab, choices: Make
) -> None:
    del lab.compute.installed[PackKind.TRAINER]
    plan = lab.post("/plan", choices(TINY_ID))
    assert not plan["can_start"]
    assert plan["blocked"] == {
        "code": "compute.pack_missing",
        "detail": f"The add-on pack “Sample: {PackKind.TRAINER.value}” is not installed.",
        "next_step": "Open Compute, choose Add-on packs and install it.",
    }


# The model line


def test_a_line_knows_its_training(lab: Lab, choices: Make) -> None:
    line = TrainingOfALine(lambda line_id: service().rows(line_id=line_id), service().folder)
    assert line.stage_status(CLAIMS_LINE_ID, Stage.TRAIN).state is StageState.NOT_STARTED
    assert not line.holdings(CLAIMS_LINE_ID)

    lab.compute.speed = 1.0  # it does not end by itself during the test
    run = start(lab, choices(TINY_ID))["runs"][0]
    status = line.stage_status(CLAIMS_LINE_ID, Stage.TRAIN)
    assert status.state is StageState.RUNNING
    assert [active.run_id for active in status.active_runs] == [run["id"]]
    [blocker] = line.blockers(CLAIMS_LINE_ID, LineAction.DELETE)
    assert "Sample" in blocker.reason
    lab.post(f"/runs/{run['id']}/cancel")
    assert lab.wait(run["id"])["state"] == "cancelled"
    assert not line.blockers(CLAIMS_LINE_ID, LineAction.ARCHIVE)

    lab.compute.speed = 100_000.0
    second = start(lab, choices(TINY_ID))["runs"][0]
    lab.wait(second["id"])
    assert line.stage_status(CLAIMS_LINE_ID, Stage.TRAIN).state is StageState.DONE
    assert [holding.count for holding in line.holdings(CLAIMS_LINE_ID)] == [2]
    folder = service().folder(second["id"]).path
    assert folder.is_dir()
    line.delete_line(CLAIMS_LINE_ID)
    assert not folder.exists()
    assert lab.get("/runs", line_id=CLAIMS_LINE_ID) == []


def test_the_result_is_kept_where_the_registry_finds_it(lab: Lab, choices: Make) -> None:
    run = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    files = lab.get(f"/runs/{run['id']}/files")
    assert {"adapter_model.safetensors", "adapter_config.json", "run.yaml"} <= {
        file["name"] for file in files
    }
    for file in files:
        [user] = artifacts.users(file["digest"].removeprefix("sha256:"))
        assert (user.object_type, user.object_id) == (RUN_FILES, run["id"])
        with artifacts.open(file["digest"].removeprefix("sha256:")) as stream:
            assert len(stream.read()) == file["size_bytes"]
    line = TrainingOfALine(lambda line_id: service().rows(line_id=line_id), service().folder)
    line.delete_line(CLAIMS_LINE_ID)
    assert not artifacts.users(files[0]["digest"].removeprefix("sha256:"))


def test_a_result_that_the_disk_has_no_room_for_is_stored_later(
    lab: Lab, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_room(file: Path, kind: str) -> str:
        raise DiskFullError(file.parent)

    with monkeypatch.context() as full:
        full.setattr("nx_engine.core.artifacts.put_file", no_room)
        run_id = start(lab, choices(TINY_ID))["runs"][0]["id"]
        until = time.monotonic() + 20
        while "cannot be stored yet" not in (lab.get(f"/runs/{run_id}")["reason"] or ""):
            assert time.monotonic() < until
            time.sleep(0.05)
        now = lab.get(f"/runs/{run_id}")
        assert now["state"] == "running" and "Free at least" in now["next_step"]
    run = lab.wait(run_id)
    assert run["state"] == "succeeded" and "cannot be stored" not in run["reason"]
    assert run["has_result"]


# Run files


def test_the_same_choices_give_the_same_file(lab: Lab, choices: Make) -> None:
    body = choices(TINY_ID)
    first, second = lab.post("/plan", body), lab.post("/plan", body)
    assert first["candidates"][0]["run_file"] == second["candidates"][0]["run_file"]
    run = start(lab, body)["runs"][0]
    file = lab.client.get(f"{lab.api}/runs/{run['id']}/file").text
    assert file == first["candidates"][0]["run_file"]
    assert load_run_file(file).digest == first["candidates"][0]["digest"]


def test_a_run_started_again_from_its_file_has_the_same_settings(lab: Lab, choices: Make) -> None:
    first = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    file = lab.client.get(f"{lab.api}/runs/{first['id']}/file").text
    body = {"project_id": first["project_id"], "line_id": first["line_id"], "run_file": file}
    second = lab.wait(lab.post("/runs/from-file", body, status=201)["id"])
    assert second["repeats_run_id"] == first["id"]
    assert lab.client.get(f"{lab.api}/runs/{second['id']}/file").text == file
    same = lab.get(f"/runs/{second['id']}/differences")
    assert same == {"repeats_run_id": first["id"], "known": True, "differences": []}

    # Another version of a package: it is listed.
    record = host.runs_dir() / second["id"] / "record.json"
    record.write_text(record.read_text().replace('"sample-package": "0"', '"sample-package": "1"'))
    changed = lab.get(f"/runs/{second['id']}/differences")["differences"]
    assert changed == [{"name": "package sample-package", "then": "0", "now": "1"}]

    third = lab.post(f"/runs/{first['id']}/repeat", status=201)
    assert third["repeats_run_id"] == first["id"]


def test_a_file_with_an_unknown_field_is_refused(lab: Lab, choices: Make) -> None:
    file = lab.post("/plan", choices(TINY_ID))["candidates"][0]["run_file"] + "epochs: 3\n"
    body = {"project_id": CLAIMS_PROJECT_ID, "line_id": CLAIMS_LINE_ID, "run_file": file}
    answer = lab.client.post(lab.api + "/runs/from-file", json=body)
    assert answer.status_code == 422
    assert "epochs" in answer.json()["detail"]
    assert lab.get("/runs", line_id=CLAIMS_LINE_ID) == []


def test_a_dataset_that_changed_stops_the_start(lab: Lab, choices: Make) -> None:
    file = lab.post("/plan", choices(TINY_ID))["candidates"][0]["run_file"]
    digest = load_run_file(file).stages[0].dataset.digest
    body = {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "run_file": file.replace(digest, "sha256:" + "f" * 64),
    }
    answer = lab.client.post(lab.api + "/runs/from-file", json=body)
    assert answer.json()["code"] == "training.dataset_digest_mismatch"
    assert lab.compute.runs == {}
    # The refused start is kept, so that nobody has to guess what happened.
    kept = lab.get("/runs", line_id=CLAIMS_LINE_ID)[0]
    assert (kept["state"], kept["code"]) == ("failed", "training.dataset_digest_mismatch")


# What stays behind


def test_a_start_and_an_end_are_in_the_activity_log(lab: Lab, choices: Make) -> None:
    run = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    entries = lab.security.audit.search(AuditFilter(object_id=run["id"])).entries
    assert [(e.action, e.result.value) for e in reversed(entries)] == [
        ("training.run_started", "started"),
        ("training.run_ended", "succeeded"),
    ]
    lab.get(f"/runs/{run['id']}")
    assert len(lab.security.audit.search(AuditFilter(object_id=run["id"])).entries) == 2


def test_everything_in_trn_9_is_stored(lab: Lab, choices: Make) -> None:
    run = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    record = lab.get(f"/runs/{run['id']}/record")
    assert record["seed"] == 42
    assert record["environment"]["code_version"]
    assert record["environment"]["packages_digest"].startswith("sha256:")
    assert record["datasets"][0]["version_id"] == CHAT_VERSION_ID
    assert record["gpu_hours"] > 0
    assert record["compute_estimate"]["flops"] > 0


def test_a_tiny_model_without_a_gpu_and_a_large_one(lab: Lab, choices: Make) -> None:
    from nx_engine.fakes.compute import laptop

    lab.compute.machine = laptop()
    plan = lab.post("/plan", choices(TINIEST_ID, OPEN_STUDENT_ID))
    tiny, large = plan["candidates"]
    assert load_run_file(tiny["run_file"]).target.kind.value == "local_cpu"
    assert large["problems"][0]["code"] == "training.no_gpu"
    assert large["problems"][0]["next_step"]
    # The choice between 16, 8 and 4 bits says what it saves, and why it is off.
    assert [w["available"] for w in large["weights"]] == [True, False, False]
    assert large["weights"][2]["reason"]
    assert large["weights"][2]["saved_bytes"] == str(4_000_000_000 * 12 // 8)


def test_the_module_answers_its_contract(lab: Lab) -> None:
    from nx_engine.contracts.training import Training

    assert isinstance(registry.get(Training), Training)
    assert registry.get(Catalogue) is lab.catalogue


def test_another_module_can_start_a_run_that_may_not_fit_and_says_why(
    lab: Lab, choices: Callable[..., dict[str, Any]]
) -> None:
    """For a distillation, whose plan asked the person (#14, dev12)."""
    spec = load_run_file(lab.post("/plan", choices(TINY_ID))["candidates"][0]["run_file"])
    lab.compute.too_large.add(TINY_ID)
    training = service()
    with pytest.raises(Exception, match="22 GB are free"):
        training.launch(spec, project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    run = training.launch(
        spec,
        project_id=CLAIMS_PROJECT_ID,
        line_id=CLAIMS_LINE_ID,
        override_reason="The person saw the estimate and starts it anyway.",
    )
    assert lab.wait(run.id)["state"] == "succeeded"
    assert lab.compute.overrides[run.id].reason.startswith("The person saw the estimate")
    [entry] = [
        one
        for one in lab.security.audit.search(AuditFilter(object_id=run.id)).entries
        if one.action == "training.run_started"
    ]
    assert entry.details["override_reason"] == "The person saw the estimate and starts it anyway."


def test_a_run_on_a_server_says_what_the_app_does_and_when_the_line_is_down(
    lab: Lab, choices: Make
) -> None:
    """`ComputeRun.step` and `connected` reach the page of the run (#14, dev223)."""
    lab.compute.speed = 1.0  # it does not end by itself during the test
    run = start(lab, choices(TINY_ID))["runs"][0]
    seen = lab.get(f"/runs/{run['id']}")
    assert (seen["server_step"], seen["connected"]) == (None, True)
    sending = "Sending the model and the data to GPU server: 1.2 GB of 4 GB"
    lab.compute.runs[run["id"]] = replace(lab.compute.runs[run["id"]], step=sending)
    assert lab.get(f"/runs/{run['id']}")["server_step"] == sending
    away = "The server does not answer since 10:02. The run goes on there."
    lab.compute.runs[run["id"]] = replace(lab.compute.runs[run["id"]], step=away, connected=False)
    seen = lab.get(f"/runs/{run['id']}")
    assert (seen["server_step"], seen["connected"]) == (away, False)
    lab.post(f"/runs/{run['id']}/cancel")
    ended = lab.wait(run["id"])
    assert (ended["server_step"], ended["connected"]) == (None, True)


def test_a_run_paused_before_it_began_says_why_and_can_be_started_anyway(
    lab: Lab, choices: Make
) -> None:
    """Somebody else uses the GPU of the server (#14, dev223)."""
    lab.compute.speed = 1.0  # neither ends by itself during the test
    first = start(lab, choices(TINY_ID))["runs"][0]
    second = start(lab, choices(TINY_ID))["runs"][0]
    lab.compute.queue.remove(second["id"])
    lab.compute.runs[second["id"]] = replace(
        lab.compute.runs[second["id"]],
        state=RunState.PAUSED,
        reason="Another program uses the GPU: python (dana).",
        next_step="Wait until it ends, or resume to start anyway.",
    )
    seen = lab.get(f"/runs/{second['id']}")
    assert (seen["state"], seen["started_at"]) == ("paused", None)
    assert seen["reason"] == "Another program uses the GPU: python (dana)."
    assert seen["next_step"] == "Wait until it ends, or resume to start anyway."
    assert lab.post(f"/runs/{second['id']}/resume")["state"] == "queued"
    lab.post(f"/runs/{first['id']}/cancel")
    assert lab.wait(second["id"], ("running",))["reason"] is None
    lab.post(f"/runs/{second['id']}/cancel")
    assert lab.wait(second["id"])["state"] == "cancelled"


def test_a_run_keeps_its_estimate_its_fit_check_and_the_price_of_its_hours(
    lab: Lab, choices: Make
) -> None:
    """For the charts of a run (#14, dev168) and the spend against an estimate (VIS-8, dev6)."""
    [gpu] = lab.compute.targets()[0].gpus
    made_up = GpuPrice(
        id="sample-gpu-price",
        path=PurchasePath.parse(THIS_COMPUTER),
        currency="USD",
        starts_on=date(2026, 1, 1),
        read_on=date(2026, 1, 1),
        source_url=None,
        source_note="Made up for a test.",
        gpu=price_name(gpu),
        hourly_micros=1_500_000,
    )
    registry.current().provide(
        Pricing, FakePricing(gpu_prices=[made_up], now=lambda: datetime.now(UTC))
    )
    planned = lab.post("/plan", choices(TINY_ID))["candidates"][0]
    run = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    estimate = run["estimate"]
    for name in ("memory", "memory_bytes", "memory_limit_bytes", "low_seconds", "high_seconds"):
        assert estimate[name] == planned[name], name
    assert (estimate["cost_high_micros"], estimate["currency"]) == (
        planned["cost_high_micros"],
        planned["currency"],
    )
    assert (run["price_per_hour_micros"], run["price_currency"]) == ("1500000", "USD")
    allowed = FakeFit().may_start(CLAIMS_LINE_ID, RunKind.TUNE)
    assert (run["estimate_id"], run["verdict_id"]) == (allowed.estimate_id, allowed.verdict_id)
    assert service().get_run(run["id"]).verdict_id == allowed.verdict_id


def test_a_run_without_a_price_or_an_estimate_says_so(lab: Lab, choices: Make) -> None:
    run = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    assert (run["price_per_hour_micros"], run["price_currency"]) == (None, None)
    with db.session() as session:
        session.execute(sa.update(RunRow).where(RunRow.id == run["id"]).values(estimate=None))
    assert lab.get(f"/runs/{run['id']}")["estimate"] is None, "an older run"


def test_a_run_that_ended_names_the_version_that_the_registry_made(lab: Lab, choices: Make) -> None:
    """For a link to the test chat on the page of the run (#14, dev223)."""

    class Versions:
        """Stands in for the registry, which makes a version when a run has succeeded."""

        def find_by_run(self, run_id: str) -> Any:
            return SimpleNamespace(id=f"version-of-{run_id}")

    registry.current().provide(Registry, cast(Registry, Versions()))
    lab.compute.speed = 1.0  # it does not end by itself during the test
    run = start(lab, choices(TINY_ID))["runs"][0]
    assert lab.get(f"/runs/{run['id']}")["version_id"] is None, "not before it ends"
    lab.post(f"/runs/{run['id']}/cancel")
    assert lab.wait(run["id"])["version_id"] is None, "a cancelled run left no result yet"
    lab.compute.speed = 100_000.0
    other = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    assert other["version_id"] == f"version-of-{other['id']}"


def test_another_module_hears_what_a_launch_would_refuse_before_there_is_a_dataset(
    lab: Lab, choices: Make
) -> None:
    """For the plan of a distillation, hours before the teacher has answered (#14, dev12)."""
    training = service()
    spec = load_run_file(lab.post("/plan", choices(TINY_ID))["candidates"][0]["run_file"])
    assert training.check(spec, project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID) == []

    lab.cost.set_budget(
        Budget(
            name="Sample budget",
            scope=BudgetScope.PROJECT,
            scope_id=CLAIMS_PROJECT_ID,
            spending=Spending.TRAINING,
            limit=Money.from_decimal("1", "USD"),  # the stand-in says at most 2 USD
        )
    )
    lab.compute.too_large.add(TINY_ID)
    lab.catalogue.block(TINY_ID)
    found = training.check(spec, project_id=CLAIMS_PROJECT_ID, line_id=ARCHIVED_LINE_ID)
    codes = [problem.code for problem in found]
    assert codes[0] == "projects.line_archived"
    assert any(code.startswith("catalogue.") for code in codes)
    assert "compute.does_not_fit" in codes
    assert any(code.startswith("cost.") for code in codes)
    assert all(problem.detail and problem.next_step for problem in found)
    assert lab.compute.runs == {}, "nothing was started"
    assert lab.get("/runs", line_id=CLAIMS_LINE_ID) == []


def test_a_run_that_waits_in_the_cluster_says_why_and_when_it_may_begin(
    lab: Lab, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#141: `compute` knows the queue of the cluster. The state comes from there too."""
    from nx_engine.contracts.compute import RunState as ComputeRunState

    lab.compute.speed = 1.0  # it does not end by itself during the test
    run = start(lab, choices(TINY_ID))["runs"][0]
    real = lab.compute.get_run
    at = datetime(2026, 12, 25, 11, 30, tzinfo=UTC)

    def waiting(run_id: str) -> Any:
        return replace(
            real(run_id), state=ComputeRunState.QUEUED, expected_start=at, interruptions=2,
            reason="It is the next one of Claims.", next_step="Wait.",
        )  # fmt: skip

    monkeypatch.setattr(lab.compute, "get_run", waiting)
    view = lab.get(f"/runs/{run['id']}")
    assert (view["state"], view["reason"], view["next_step"]) == (
        "queued",
        "It is the next one of Claims.",
        "Wait.",
    )
    assert view["expected_start"].startswith("2026-12-25T11:30")
    assert view["interruptions"] == 2
    monkeypatch.undo()
    lab.post(f"/runs/{run['id']}/cancel")
    lab.wait(run["id"])


def test_a_look_at_the_choices_asks_nobody(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    """A person decides about the dataset that somebody wants to use, and not about all of them."""
    asked: list[bool] = []
    real = lab.datasets.require_trainable

    def look(version_id: str, *, ask: bool = True) -> DatasetVersion:
        asked.append(ask)
        return real(version_id, ask=ask)

    monkeypatch.setattr(lab.datasets, "require_trainable", look)
    lab.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    assert asked
    assert not any(asked)

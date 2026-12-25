"""A base model that is not on this computer yet: its download is the first step of the run."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.catalogue import CatalogueError, FetchEstimate, LocalModel, ModelGap
from nx_engine.contracts.security import AuditFilter
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OTHER_STUDENT_ID

from ..downloads import Download, with_downloads
from ..service import service
from .conftest import Lab
from .worker_compute import TINY_ID

Make = Callable[..., dict[str, Any]]
SIZE = 6_000_000_000


class SlowNetwork:
    """Holds each download until the test says what happens to it."""

    def __init__(self, lab: Lab, model_id: str) -> None:
        self.catalogue = lab.catalogue
        self.model_id = model_id
        self.folder: Path = self.catalogue._folders.pop(model_id)
        self.arrived = threading.Event()
        self.error: CatalogueError | None = None
        self.calls: list[dict[str, Any]] = []
        self.stopped = 0

    def fetch(self, model_id: str, **how: Any) -> LocalModel:
        assert model_id == self.model_id
        self.calls.append(how)
        while not self.arrived.wait(0.01):
            how["on_progress"](SIZE // 4, SIZE)
            if how["is_cancelled"]():
                self.stopped += 1
                raise CatalogueError("The download was stopped.")
        if self.error:
            raise self.error
        self.catalogue.put_local_files(model_id, self.folder)
        return self.catalogue.local_files(model_id)


@pytest.fixture
def network(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowNetwork]:
    slow = SlowNetwork(lab, TINY_ID)
    monkeypatch.setattr(lab.catalogue, "fetch", slow.fetch)
    yield slow
    slow.arrived.set()


def start(lab: Lab, body: dict[str, Any]) -> list[dict[str, Any]]:
    plan = lab.post("/plan", body)
    digests = [c["digest"] for c in plan["candidates"] if c["can_start"]]
    launch = lab.post("/launches", {"choices": body, "confirmed": digests}, status=201)
    runs: list[dict[str, Any]] = launch["runs"]
    return runs


def eventually(check: Callable[[], object]) -> None:
    until = time.monotonic() + 10
    while not check():
        assert time.monotonic() < until, "this did not happen in 10 seconds"
        time.sleep(0.01)


def test_the_download_is_part_of_the_plan(
    lab: Lab, choices: Make, network: SlowNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        lab.catalogue,
        "fetch_estimate",
        lambda model_id: FetchEstimate(missing_bytes=SIZE, seconds=600.0),
    )
    plan = lab.post("/plan", choices(TINY_ID, OPEN_STUDENT_ID))
    missing, here = plan["candidates"]
    assert missing["can_start"] and not missing["problems"]
    assert missing["must_download"] and not here["must_download"]
    assert (missing["download_bytes"], missing["download_seconds"]) == (str(SIZE), 600)
    assert (here["order"], missing["order"]) == (1, 2), "the one that is here does not wait"
    # 1,800 to 3,600 seconds for each. The download can go on while the other one trains.
    assert (plan["low_seconds"], plan["high_seconds"]) == (3600, 7800)
    assert network.calls == [], "a plan downloads nothing"


def test_a_time_that_nobody_knows_is_not_hidden(
    lab: Lab, choices: Make, network: SlowNetwork
) -> None:
    plan = lab.post("/plan", choices(TINY_ID))
    assert plan["candidates"][0]["download_seconds"] is None
    [warning] = [one for one in plan["warnings"] if "download" in one]
    assert "does not contain the download of Sample Tiny Student" in warning


def test_the_total_time_with_downloads() -> None:
    assert with_downloads(100, 200, [(100, None)]) == (100, 200)
    assert with_downloads(200, 400, [(100, 50.0), (100, None)]) == (200, 450)
    assert with_downloads(200, 400, [(100, 500.0), (100, None)]) == (600, 900)
    assert with_downloads(None, None, [(None, 500.0)]) == (None, None)


def test_a_model_without_a_chat_template_cannot_start(lab: Lab, choices: Make) -> None:
    folder = lab.catalogue._folders[TINY_ID]
    lab.catalogue.put_local_files(TINY_ID, folder, gaps=[ModelGap.CHAT_TEMPLATE])
    candidate = lab.post("/plan", choices(TINY_ID))["candidates"][0]
    assert not candidate["can_start"]
    assert candidate["problems"][0]["code"] == "catalogue.model_incomplete"
    options = {m["id"]: m for m in lab.get("/options", **_line(choices))["models"]}
    assert "chat template" in options[TINY_ID]["blocked_reason"]


def test_a_run_waits_for_its_model_and_the_others_go_on(
    lab: Lab, choices: Make, network: SlowNetwork
) -> None:
    waiting, other = start(lab, choices(TINY_ID, OPEN_STUDENT_ID))
    assert (waiting["state"], waiting["code"]) == ("queued", "downloading")
    assert "starts by itself" in waiting["reason"]
    assert lab.wait(other["id"])["state"] == "succeeded"
    eventually(lambda: lab.get(f"/runs/{waiting['id']}")["loading"]["total_bytes"])
    loading = lab.get(f"/runs/{waiting['id']}")["loading"]
    assert (loading["done_bytes"], loading["total_bytes"]) == (str(SIZE // 4), str(SIZE))
    assert network.calls[0]["to_train"] and network.calls[0]["job_id"] == waiting["id"]

    network.arrived.set()
    run = lab.wait(waiting["id"])
    assert (run["state"], run["code"], run["loading"]) == ("succeeded", "finished", None)
    assert service().row(run["id"]).base_weights_digest


def test_a_download_that_fails_ends_only_its_own_run(
    lab: Lab, choices: Make, network: SlowNetwork
) -> None:
    network.error = CatalogueError("The disk is full.", next_step="Free 6 GB, then try again.")
    network.arrived.set()
    waiting, other = start(lab, choices(TINY_ID, OPEN_STUDENT_ID))
    run = lab.wait(waiting["id"])
    assert (run["state"], run["code"], run["reason"], run["next_step"]) == (
        "failed",
        "catalogue.error",
        "The disk is full.",
        "Free 6 GB, then try again.",
    )
    assert lab.wait(other["id"])["state"] == "succeeded"
    assert all(one.free for one in lab.cost._held.values()), "no money is held any more"


def test_a_run_can_be_cancelled_during_the_download(
    lab: Lab, choices: Make, network: SlowNetwork
) -> None:
    [waiting] = start(lab, choices(TINY_ID))
    run = lab.post(f"/runs/{waiting['id']}/cancel")
    assert (run["state"], run["code"], run["loading"]) == ("cancelled", "cancelled", None)
    assert network.stopped == 1
    assert waiting["id"] not in lab.compute.runs, "nothing was handed over"
    actions = [entry.action for entry in lab.security.audit.search(AuditFilter()).entries]
    assert "training.run_cancelled" in actions


def test_a_licence_that_ends_during_the_download_stops_the_run(
    lab: Lab, choices: Make, network: SlowNetwork
) -> None:
    [waiting] = start(lab, choices(TINY_ID))
    lab.catalogue.block(TINY_ID, "A new rule blocks this model.")
    network.arrived.set()
    run = lab.wait(waiting["id"])
    assert run["state"] == "failed"
    assert "A new rule blocks this model." in run["reason"]
    assert waiting["id"] not in lab.compute.runs


def test_the_next_engine_goes_on_with_a_download(
    lab: Lab, choices: Make, network: SlowNetwork
) -> None:
    body = choices(TINY_ID)
    lab.compute.too_large.add(TINY_ID)
    body["candidates"][0]["override_reason"] = "This is only a test."
    [waiting] = start(lab, body)
    training = service()
    training.stop_watching()
    assert network.stopped == 1
    row = training.row(waiting["id"])
    assert (row.state, row.code) == ("queued", "downloading"), "closing the app is no end"

    training._started_here.clear()  # as in a new engine
    training._held_here.clear()
    training.look_after_runs()
    network.arrived.set()
    assert lab.wait(waiting["id"])["state"] == "succeeded"
    assert lab.compute.overrides[waiting["id"]].reason == "This is only a test."
    training.look_after_runs()
    assert len(network.calls) == 2, "and it starts once"


def test_a_run_that_compute_has_already_is_not_started_twice(lab: Lab, choices: Make) -> None:
    [run] = start(lab, choices(OTHER_STUDENT_ID))
    training = service()
    training._change(run["id"], start_with={})  # the engine ended right after the hand-over
    training._started_here.clear()
    training.look_after_runs()
    assert training.row(run["id"]).start_with is None
    assert lab.wait(run["id"])["state"] == "succeeded"


def test_the_time_left_needs_a_few_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr("nx_engine.modules.training.downloads.time.monotonic", lambda: now[0])
    download = Download()
    assert download.view().total_bytes is None
    download.report(1_000, 10_000)  # was here from an earlier try
    now[0] = 102.0
    download.report(2_000, 10_000)
    assert download.view().seconds_left is None
    now[0] = 110.0
    download.report(6_000, 10_000)
    assert download.view().seconds_left == 8, "500 bytes a second, and 4,000 are missing"


def _line(choices: Make) -> dict[str, str]:
    body = choices()
    return {"project_id": body["project_id"], "line_id": body["line_id"]}

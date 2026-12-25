"""TRN-10: the routes for the shares and the queue, with the whole module behind them. #141.

The cluster, the GPUs and the worker are made up."""

from __future__ import annotations

import functools
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts import training
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    InstalledPack,
    PackKind,
    RunSpecError,
    RunState,
    TargetKind,
)
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import AuditFilter, Identity, Security
from nx_engine.core import registry
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.datasets import CHAT_VERSION_ID, FakeDatasets
from nx_engine.modules.compute import service as module
from nx_engine.modules.compute.cluster import setup
from nx_engine.modules.compute.cluster.kube import Kube
from nx_engine.modules.compute.cluster.place import OnCluster
from nx_engine.modules.compute.cluster.service import TARGET_ID, Cluster
from nx_engine.modules.compute.cluster.settings import VARIABLE
from nx_engine.modules.compute.cluster.supply import Supply
from nx_engine.modules.compute.runs.places import Job
from nx_engine.modules.compute.service import ComputeService, _pack_for

from .sample_cluster import SampleCluster
from .sample_run import prepare
from .sample_server import free_port
from .test_estimates import Desk
from .test_runs import ENGINE, LONG, wait_for

API = "/api/v1/compute/cluster"
PROJECTS = {"claims-1": "project-a", "claims-2": "project-b", "sales-1": "project-c"}
UNITS = {"project-a": "Claims", "project-b": "Claims", "project-c": "Sales"}
NEEDS_LINUX = pytest.mark.skipif(
    sys.platform != "linux", reason="not run: the helper in a pod needs Linux"
)


class SampleTraining:
    def get_run(self, run_id: str) -> Any:
        if run_id not in PROJECTS:
            raise training.RunNotFoundError("There is no run with this ID.")
        return SimpleNamespace(project_id=PROJECTS[run_id])


class SampleProjects:
    def get(self, project_id: str) -> Any:
        return SimpleNamespace(business_unit=UNITS[project_id])


class App:
    def __init__(self, service: ComputeService, there: SampleCluster, folder: Path) -> None:
        self.service, self.there, self.folder = service, there, folder

    def submit(self, run_id: str, **settings: Any) -> None:
        run_dir = self.folder / run_id
        prepare(run_dir, kind=training.TargetKind.CLUSTER, target_id=TARGET_ID)
        model = self.folder / "model"
        model.mkdir(exist_ok=True)
        (model / "config.json").write_text("{}")
        spec = Desk().spec(CHAT_VERSION_ID, **settings)
        spec["target"] = {"kind": "ssh", "id": TARGET_ID}
        self.service.submit(
            spec, target_id=TARGET_ID, run_id=run_id, run_dir=run_dir, model_dir=model
        )


@pytest.fixture
def app(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[App]:
    """The real service with the settings that the Helm chart gives to the team server."""
    there = SampleCluster(tmp_path / "cluster", nodes=1, gpus=1)
    token = tmp_path / "token"
    token.write_text("sample-account")
    settings = {
        "namespace": "runs",
        "engine": f"127.0.0.1:{(port := free_port())}",
        "port": port,
        "image": "sample/python:3.12",
        "token_file": str(token),
    }
    monkeypatch.setenv(VARIABLE, json.dumps(settings))
    # Only a computer inside the cluster knows its names. Behind a proxy nobody looks them up.
    egress = registry.get(Security).egress
    monkeypatch.setattr(egress, "_look_up", lambda host, port: ["10.0.0.1"])
    monkeypatch.setattr(setup, "Kube", functools.partial(Kube, transport=there.transport))
    monkeypatch.setattr(
        Cluster,
        "pack",
        lambda self: InstalledPack(kind=PackKind.TRAINER, version="1.0.0", root=Path()),
    )
    monkeypatch.setattr(Cluster, "install", lambda self, link: iter(()))
    monkeypatch.setattr(Cluster, "python", lambda self, link: "python")

    def command(python: str, job: Job, folder: str) -> list[str]:
        speed = {"claims-1": "1", "claims-2": "60"}.get(job.run_id, "1000000")
        options = ["--run-dir", folder, "--speed", speed]
        return [sys.executable, "-m", "nx_engine.fakes.training", *options]

    monkeypatch.setattr(module, "OnCluster", functools.partial(OnCluster, command=command))
    monkeypatch.setenv("PYTHONPATH", ENGINE)
    found = module.create()
    provide = registry.current().provide
    provide(Compute, cast(Compute, found))
    provide(Catalogue, FakeCatalogue([Desk.model()]))
    provide(Datasets, FakeDatasets())
    provide(training.Training, cast(training.Training, SampleTraining()))
    provide(Projects, cast(Projects, SampleProjects()))
    yield App(found, there, tmp_path)
    found.stop()
    there.close()


def test_without_a_cluster(client: TestClient) -> None:
    answer = client.get(API)
    assert answer.json() == {
        "is_set_up": False,
        "overview": None,
        "problem": None,
        "next_step": None,
    }
    assert client.put(f"{API}/shares", json={"unit": "Claims", "gpus": 1}).status_code >= 400
    assert all(t.kind is not TargetKind.CLUSTER for t in registry.get(Compute).targets())


def test_wrong_settings_say_what_is_wrong(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(VARIABLE, '{"namespace": "Runs!", "image": "x"}')
    found = module.create()
    registry.current().provide(Compute, cast(Compute, found))
    answer = client.get(API).json()
    assert answer["is_set_up"] and answer["overview"] is None
    assert "`namespace`" in answer["problem"] and "`engine`" in answer["problem"]
    assert "`cluster`" in answer["next_step"]
    (cluster,) = [t for t in found.targets() if t.kind is TargetKind.CLUSTER]
    assert not cluster.is_reachable and cluster.problem == answer["problem"]
    found.stop()


def test_an_admin_loads_the_training_software(
    app: App, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = client.get(API)
    assert answer.status_code == 200, answer.text
    before = answer.json()["overview"]["software"]
    assert before["missing_bytes"] == before["size_bytes"] > 10**8
    assert "files.pythonhosted.org" in before["hosts"] and before["problem"] is None
    loaded = []
    monkeypatch.setattr(Supply, "load", lambda self, signed: loaded.append(signed))
    answer = client.post(f"{API}/software")
    assert answer.status_code == 200 and len(loaded) == 1
    wanted = AuditFilter(action="compute.cluster_software_loaded")
    (entry,) = registry.get(Security).audit.search(wanted).entries
    assert entry.details == {"version": before["version"]}


@NEEDS_LINUX
@pytest.mark.timeout(2 * LONG)
def test_shares_the_queue_and_an_urgent_run(app: App, client: TestClient) -> None:
    (target,) = [t for t in app.service.targets() if t.id == TARGET_ID]
    assert target.is_reachable and target.gpus[0].name == "Sample-GPU"
    # The estimate counts with the memory of these GPUs.
    estimate = app.service.estimate(Desk().spec(CHAT_VERSION_ID), TARGET_ID)
    assert estimate.memory_limit_bytes and estimate.memory_limit_bytes < 24 * 1024**3

    given = client.put(f"{API}/shares", json={"unit": "Claims", "gpus": 1})
    assert given.status_code == 200
    assert given.json()["shares"] == [
        {"unit": "Claims", "gpus": 1, "now": 1, "in_use": 0, "waiting": 0}
    ]
    too_much = client.put(f"{API}/shares", json={"unit": "Sales", "gpus": 1})
    assert too_much.status_code == 422
    assert "The cluster has 1 GPU, and the other units have 1 of them." in too_much.text

    app.submit("claims-1")
    wait_for(lambda: app.service.get_run("claims-1").state is RunState.RUNNING)
    app.submit("claims-2")
    app.submit("sales-1")

    def runs() -> list[dict[str, Any]]:
        found = client.get(API).json()["overview"]["runs"]
        assert isinstance(found, list)
        return found

    wait_for(lambda: len(runs()) == 3)
    first, *waiting = runs()
    assert (first["run_id"], first["place"], first["is_at_work"]) == ("claims-1", None, True)
    assert {run["run_id"]: run["place"] for run in waiting} == {"claims-2": 1, "sales-1": 1}
    (sales,) = [run for run in waiting if run["unit"] == "Sales"]
    assert sales["reason"] == (
        "It is the next one of Sales. Sales has no GPUs of its own, and the others are in use."
    )

    # An urgent run of the same unit takes the GPU.
    changed = client.put(f"{API}/runs/claims-2/priority", json={"priority": "urgent"})
    assert changed.json()["priority"] == "urgent"
    # It belongs to another project, so nobody says its name to those who see this one.
    words = "It was interrupted, because a more urgent run took its GPU."
    wait_for(lambda: words in str(app.service.get_run("claims-1").reason))
    app.service._runs.join("claims-2", LONG)
    assert app.service.get_run("claims-2").state is RunState.SUCCEEDED
    assert app.service.get_run("claims-1").interruptions == 1
    entries = registry.get(Security).audit.search(AuditFilter(), limit=200).entries
    actions = [entry.action for entry in entries]
    assert actions.count("compute.cluster_share_changed") == 1
    assert actions.count("compute.run_priority_changed") == 1
    assert actions.count("compute.run_interrupted") == 1
    app.service.cancel("claims-1")
    assert app.service._runs.join("sales-1", LONG).state is RunState.SUCCEEDED


@NEEDS_LINUX
def test_runs_of_other_projects_have_no_name(
    app: App, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.submit("claims-1")
    app.submit("claims-2")
    wait_for(lambda: len(client.get(API).json()["overview"]["runs"]) == 2)
    identity = type(registry.get(Identity))
    monkeypatch.setattr(
        identity, "can", lambda self, right, project_id=None: project_id == "project-b"
    )
    runs = client.get(API).json()["overview"]["runs"]
    hidden, mine = sorted(runs, key=lambda run: run["run_id"] is not None)
    assert (hidden["run_id"], hidden["name"], hidden["reason"]) == (None, None, None)
    assert hidden["unit"] == "Claims"
    assert mine["run_id"] == "claims-2" and mine["name"]


def test_the_priority_of_a_run_that_nobody_knows(app: App, client: TestClient) -> None:
    answer = client.put(f"{API}/runs/other/priority", json={"priority": "low"})
    assert answer.status_code == 404


def test_the_run_file_has_to_name_the_cluster(app: App) -> None:
    spec = Desk().spec(CHAT_VERSION_ID)
    with pytest.raises(RunSpecError, match="sent to the cluster"):
        app.service.submit(
            spec,
            target_id=TARGET_ID,
            run_id="claims-1",
            run_dir=app.folder,
            model_dir=app.folder,
        )


@pytest.mark.parametrize(
    ("kind", "target_id", "fits"),
    [
        ("cluster", TARGET_ID, True),
        ("ssh", TARGET_ID, True),  # Run files from before `cluster` existed.
        ("cluster", "server-1", False),
        ("cluster", LOCAL_TARGET_ID, False),
        ("ssh", "server-1", True),
        ("local_cpu", "server-1", False),
    ],
)
def test_which_target_a_run_file_may_go_to(kind: str, target_id: str, fits: bool) -> None:
    raw = Desk().spec(CHAT_VERSION_ID) | {"target": {"kind": kind, "id": target_id}}
    spec = training.RunSpec.model_validate(raw)
    if fits:
        assert _pack_for(spec, target_id) is PackKind.TRAINER
    else:
        with pytest.raises(RunSpecError, match="was sent to"):
            _pack_for(spec, target_id)

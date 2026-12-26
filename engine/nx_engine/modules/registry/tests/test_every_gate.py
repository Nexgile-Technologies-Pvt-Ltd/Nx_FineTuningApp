"""With all gates on, no route in the API gets around them (REG-4, #159).

The engine is a real one with a port of its own, and so are the parts whose steps wait for a
decision. The models, the graphics card and the program that trains are stand-ins with made-up
data, see `tests/api/live.py`. The ways to release a version are in `test_gates.py`, because they
need more than one engine.
"""

from __future__ import annotations

import importlib
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from nx_engine.contracts.registry import GateKind
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID

ROOT = Path(__file__).parents[5]
CLAIMS = ROOT / "docs/api/examples/sample-claims.jsonl"
OWNER = "Sample Owner"


@dataclass
class App:
    """What a person can do with the API of the app, and nothing else."""

    http: httpx.Client
    nx: Any
    """The same with the client for scripts, for what is not the point of a test."""
    folder: Path
    project: str = ""
    line: str = ""

    def call(self, method: str, path: str, body: object = None) -> Any:
        answer = self.http.request(method, f"/api/v1{path}", json=body)
        assert answer.is_success, (method, path, answer.status_code, answer.text)
        return answer.json() if answer.content else None

    def waits(self, method: str, path: str, body: object = None, *, kind: str) -> dict[str, Any]:
        """The step does not happen, and there is an open question of this kind."""
        answer = self.http.request(method, f"/api/v1{path}", json=body)
        assert answer.status_code == 409, (method, path, answer.status_code, answer.text)
        problem: dict[str, Any] = answer.json()
        assert problem["code"] == "registry.gate_open", (method, path, problem)
        assert kind in {gate["kind"] for gate in self.open()}, (method, path)
        return problem

    def open(self) -> list[dict[str, Any]]:
        query = f"project_id={self.project}&state=open"
        found: list[dict[str, Any]] = self.call("GET", f"/registry/gates?{query}")["items"]
        return found

    def approve(self, kind: str) -> list[str]:
        """Say yes to every open question of this kind. Returns the IDs of the decisions."""
        found = []
        for gate in self.open():
            if gate["kind"] != kind:
                continue
            whole = self.call("GET", f"/registry/gates/{gate['id']}")
            answer = {"seen": whole["seen"], "approve": True, "reason": "Made-up data for a test"}
            done = self.call("POST", f"/registry/gates/{gate['id']}/decision", answer)
            found.append(done["decision"]["id"])
        assert found, f"nobody asked about {kind}"
        return found

    def job(self, job_id: str) -> dict[str, Any]:
        """The job, when it has ended."""
        until = time.monotonic() + 60
        while time.monotonic() < until:
            job: dict[str, Any] = self.call("GET", f"/core/jobs/{job_id}")
            if job["state"] in ("succeeded", "failed", "cancelled"):
                return job
            time.sleep(0.05)
        raise AssertionError(f"the job did not end: {job}")


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    folder = tmp_path_factory.mktemp("every_gate")
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(ROOT / "tests/api"))
        patch.syspath_prepend(str(ROOT / "sdk"))
        live = importlib.import_module("live")
        client = importlib.import_module("nx_finetuning").Client
        real = ("security", "sources", "router")
        with (
            live.running(folder, real=real) as engine,
            httpx.Client(
                base_url=engine.url,
                headers={"Authorization": f"Bearer {engine.token}"},
                timeout=60,
                trust_env=False,
            ) as http,
        ):
            app = App(http, client(engine.url, key=engine.token), folder)
            project = {"name": "SAMPLE Every gate", "business_unit": "Sample", "owner_name": OWNER}
            app.project = app.call("POST", "/projects", project)["id"]
            line = {"name": "Claims", "task_description": "Made up", "owner_name": OWNER}
            app.line = app.call("POST", f"/projects/{app.project}/lines", line)["id"]
            yield app
    sys.modules.pop("live", None)


def test_all_gates_are_on_until_somebody_turns_one_off(app: App) -> None:
    gates = app.call("GET", f"/registry/projects/{app.project}/gates")
    assert {it["kind"] for it in gates} == {kind.value for kind in GateKind}
    assert all(it["is_on"] for it in gates)


def _folder(app: App, name: str) -> Path:
    place = app.folder / name
    place.mkdir()
    (place / f"{name}.txt").write_text(f"SAMPLE {name}: a made-up rule.", "utf-8")
    return place


def _names(app: App) -> set[str]:
    listed = app.call("GET", f"/sources/documents?project_id={app.project}")["items"]
    return {document["name"] for document in listed}


def test_a_new_source(app: App) -> None:
    first, other = _folder(app, "first"), _folder(app, "other")
    source = app.call(
        "POST",
        "/sources/connections",
        {
            "project_id": app.project,
            "name": "Shared",
            "kind": "local_folder",
            "settings": {"folder": str(first)},
        },
    )
    place = f"/sources/connections/{source['id']}"
    app.waits("POST", f"{place}/syncs", kind="source")
    app.approve("source")
    # It fails, so the job can be started again later.
    first.rename(app.folder / "moved")
    failed = app.job(app.call("POST", f"{place}/syncs")["job_id"])
    assert failed["state"] == "failed"

    app.call("PATCH", place, {"settings": {"folder": str(other)}})
    app.waits("POST", f"{place}/syncs", kind="source")
    again = app.http.post(f"/api/v1/core/jobs/{failed['id']}/start-again")
    if again.is_success:
        assert app.job(failed["id"])["state"] == "failed"
    assert _names(app) == set(), "documents came in that nobody has said yes to"

    app.approve("source")
    assert app.job(app.call("POST", f"{place}/syncs")["job_id"])["state"] == "succeeded"
    assert _names(app) == {"other.txt"}


@pytest.fixture(scope="module")
def dataset(app: App) -> str:
    """A frozen dataset that nobody has allowed for training."""
    names = ("narrowness", "facts", "form", "citation", "per_person", "rules")
    answers = {"line_id": app.line, "answers": dict.fromkeys(names, "unknown")}
    app.call("POST", "/fit/verdicts", answers)
    ends_on = str((datetime.now(UTC) + timedelta(days=7)).date())
    why = {"kind": "other", "reason": "Made-up data for a test", "ends_on": ends_on}
    app.call("POST", "/fit/overrides", {"line_id": app.line, "approver": OWNER, **why})
    return _frozen(app, "First")


def _frozen(app: App, name: str) -> str:
    shares = {"train": 65, "validation": 10, "test": 25}
    return str(
        app.nx.datasets.from_file(
            app.line, CLAIMS, name=name, written_by="people", licence="own", shares=shares
        )["id"]
    )


def _choices(app: App, dataset: str) -> dict[str, Any]:
    return {
        "project_id": app.project,
        "line_id": app.line,
        "name": "Sample",
        "candidates": [{"model_id": OPEN_STUDENT_ID}],
        "stages": [{"dataset_version_id": dataset}],
    }


def test_a_dataset_for_training(app: App, dataset: str) -> None:
    choices = _choices(app, dataset)
    options = f"/training/options?project_id={app.project}&line_id={app.line}"
    app.call("GET", options)
    assert not any(gate["kind"] == "dataset" for gate in app.open()), "looking asks nobody"

    app.waits("POST", "/training/plan", choices, kind="dataset")
    launch = {"choices": choices, "confirmed": ["sample"]}
    app.waits("POST", "/training/launches", launch, kind="dataset")
    ranges = [{"field": "stages[0].settings.learning_rate", "low": 0.0001, "high": 0.001}]
    search = {"launch": choices, "hours": 1, "ranges": ranges}
    app.waits("POST", "/training/searches/plan", search, kind="dataset")
    begin = {"choices": search, "confirmed": "sample"}
    app.waits("POST", "/training/searches", begin, kind="dataset")

    [decision] = app.approve("dataset")
    plan = app.call("POST", "/training/plan", choices)
    launch["confirmed"] = [it["digest"] for it in plan["candidates"]]
    [run] = app.call("POST", "/training/launches", launch)["runs"]
    app.nx.training.wait(run["id"])

    # The decision ends, and what ran before does not run again.
    app.call("POST", f"/registry/decisions/{decision}/end", {"reason": "A row was wrong."})
    app.waits("POST", f"/training/runs/{run['id']}/repeat", kind="dataset")
    file = app.http.get(f"/api/v1/training/runs/{run['id']}/file").text
    begin_from_file = {"project_id": app.project, "line_id": app.line, "run_file": file}
    app.waits("POST", "/training/runs/from-file", begin_from_file, kind="dataset")
    found = app.call("GET", f"/training/runs/{run['id']}/checkpoints")
    [checkpoint, *_] = found["checkpoints"]
    fork = {"stage": checkpoint["stage"], "step": checkpoint["step"], "changes": {}}
    app.waits("POST", f"/training/runs/{run['id']}/fork", fork, kind="dataset")
    states = [it["state"] for it in app.nx.training.list(app.line)]
    assert sorted(states) == ["failed", "failed", "failed", "succeeded"]


def test_a_model_that_writes_or_judges_training_data(app: App, dataset: str) -> None:
    draft = app.nx.datasets.from_file(
        app.line, CLAIMS, name="Draft", written_by="people", licence="own", freeze=False
    )["id"]
    place = f"/datasets/versions/{draft}"
    teacher = {"model_id": OPEN_TEACHER_ID}
    for way in ("refusals", "worse-answers"):
        app.waits("POST", f"{place}/{way}", teacher, kind="teacher")
    # This made-up dataset gives these nothing to do. `test_teacher_gate.py` of `datasets` has a
    # dataset for each of them.
    for way in ("pairs", "unanswered", "made-up", "support", "copies/compare"):
        answer = app.http.post(f"/api/v1{place}/{way}", json=teacher)
        assert answer.is_client_error, way
    assert app.call("GET", f"{place}/runs") == []

    app.approve("teacher")
    app.call("POST", f"{place}/worse-answers", teacher)
    assert len(app.call("GET", f"{place}/runs")) == 1


def test_where_the_requests_go(app: App) -> None:
    router = "/router"

    def model(name: str) -> str:
        body = {
            "name": f"Sample: {name}",
            "kind": "open",
            "model_id": OPEN_STUDENT_ID,
            "base_url": f"https://{name}.example/v1",
            "upstream_model": "sample",
            "region": "eu",
            "api_key": "made-up-for-a-test",
        }
        return str(app.call("POST", f"{router}/targets", body)["target"]["id"])

    first, second = model("first"), model("second")
    agent = {"name": "Sample: Agent", "project_id": app.project, "model": first}
    agent_id = app.call("POST", f"{router}/agents", agent)["agent"]["id"]

    app.waits("PUT", f"{router}/agents/{agent_id}", agent | {"model": second}, kind="routing")
    rules = {"rules": [{"id": "all", "name": "All", "models": [second]}]}
    draft = {"policy": rules, "revision": None}
    app.call("PUT", f"{router}/policy/draft", draft)
    activate = {"revision": 1, "reason": "Sample"}
    app.waits("POST", f"{router}/policy/draft/activate", activate, kind="routing")
    now = app.call("GET", f"{router}/policy")["active"]["version"]
    assert now["number"] == 1
    assert app.call("GET", f"{router}/agents")[0]["model"] == first

    app.approve("routing")
    active = app.call("POST", f"{router}/policy/draft/activate", activate)
    assert active["active"]["version"]["number"] == 2
    # The way back never waits.
    app.call("POST", f"{router}/policy/return", {"version_id": now["id"]})

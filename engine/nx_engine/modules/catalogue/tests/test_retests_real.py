"""E12.6 with nothing made up but the models and the claims: the real training, the real model
server and the real rules for a release. #112, "Path test with two tiny models".

    NX_PACK_TESTS=1 NX_PACK_FOLDER=<folder> uv run pytest <this file> -p no:xdist

`NX_PACK_FOLDER` keeps the add-on packs. An empty folder is fine: the test then loads about 1 GB.
It takes about four minutes on four cores without a GPU.

The models have random weights and learn 400 made-up claims. The test proves that the path works,
and says nothing about any real model. Two things are played, and both are not part of E12.6:

- The release of the first version. A model of random weights does not pass the safety cases, so the
  real gate refuses it, and rightly.
- `Evaluation.assess` is the real one, called directly while dev172 has not switched it on (#16).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.registry import Registry, Version, VersionStatus
from nx_engine.contracts.training import RunSpec, Training
from nx_engine.core import artifacts, registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.testing import BASE_URL

PACKS = os.environ.get("NX_PACK_FOLDER", "")
ROOT = Path(__file__).parents[5]
MAKE_MODEL = ROOT / "tests" / "acceptance" / "scenario_08" / "make_model.py"
CLAIMS = ROOT / "docs" / "api" / "examples" / "sample-claims.jsonl"
APACHE = Path(__file__).with_name("licence_texts") / "apache-2.0.txt"
PARTS = frozenset({"datasets", "evaluation", "training", "serving"})

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("NX_PACK_TESTS") != "1" or not PACKS,
        reason="set NX_PACK_TESTS=1 and NX_PACK_FOLDER",
    ),
    pytest.mark.timeout(1_200),
]

THINGS = (
    ("train ride", "travel"),
    ("lunch with a customer", "meals"),
    ("laptop bag", "equipment"),
    ("hotel night", "travel"),
)
TOWNS = ("Aville", "Beton", "Cedarby", "Dorfheim", "Eastport", "Fallow", "Greenham")
OPEN_CASES, HIDDEN_CASES = 60, 24


def case(number: int) -> dict[str, object]:
    """Made up, and worded like the rows of the training."""
    thing, kind = THINGS[number % len(THINGS)]
    town, euros = TOWNS[number % len(TOWNS)], 20 + 3 * number
    question = f"SAMPLE claim {1001 + number}: one {thing} in {town} for {euros} euros."
    return {
        "question": f"{question} Which kind is it?",
        "reference": kind,
        "slice": kind,
        "critical": number < 3,
        "blind": number >= OPEN_CASES,
        "history": [],
        "passages": [],
        "importance": "normal",
    }


class App:
    def __init__(self, client: TestClient, place: Path) -> None:
        self.client, self.place = client, place

    def call(self, method: str, path: str, **more: Any) -> Any:
        answer = self.client.request(method, f"/api/v1{path}", **more)
        assert answer.status_code < 400, f"{method} {path}: {answer.text}"
        return answer.json() if answer.content else None

    def until(self, done: Callable[[], Any], seconds: float = 300) -> Any:
        end = time.monotonic() + seconds
        while not (found := done()):
            assert time.monotonic() < end, "it took too long"
            time.sleep(0.2)
        return found

    def install(self, kind: PackKind) -> None:
        def state() -> str:
            packs = self.call("GET", "/compute/packs")["items"]
            return next(str(pack["state"]) for pack in packs if pack["kind"] == kind.value)

        if state() != "ready":
            self.call("POST", f"/compute/packs/{kind.value}/install")
            self.until(lambda: state() == "ready", 600)

    def python(self, kind: PackKind, *words: object) -> None:
        program = registry.get(Compute).require_pack(kind).programs["python"]
        done = subprocess.run(
            [str(program), "-I", *map(str, words)], capture_output=True, text=True, timeout=280
        )
        assert done.returncode == 0, done.stderr[-2_000:]

    def bring(self, folder: Path) -> str:
        """Into the catalogue, as the import page does it."""
        shutil.copy(APACHE, folder / "LICENSE")
        source = {"folder": str(folder), "name": folder.name}
        look = self.call("POST", "/catalogue/import/look", json=source | {"allow": True})
        self.call("POST", "/catalogue/import", json=source | {"revision": None})

        def is_here() -> bool:
            found = self.call("GET", "/catalogue/models", params={"text": folder.name})["items"]
            return any(it["id"] == look["model_id"] and it["files"] == "here" for it in found)

        self.until(is_here)
        return str(look["model_id"])

    def tiny_model(self, name: str, seed: int) -> str:
        self.python(PackKind.MODEL_SERVER, MAKE_MODEL, self.place / name, seed)
        return self.bring(self.place / name)

    # --- a model line that is ready for training ---------------------------------------

    def line(self) -> dict[str, str]:
        owner = {"name": "SAMPLE Claims", "owner_name": "Sample Owner"}
        project = self.call("POST", "/projects", json=owner | {"business_unit": "Sample unit"})
        path = f"/projects/{project['id']}/lines"
        task = {"task_description": "Say which kind of cost a claim is"}
        ids = {
            "project_id": str(project["id"]),
            "line_id": str(self.call("POST", path, json=owner | task)["id"]),
        }
        name = "sample-claims.jsonl"
        kept = self.call(
            "POST",
            "/datasets/files",
            params={"name": name},
            content=CLAIMS.read_bytes(),
            headers={"content-type": "application/octet-stream"},
        )
        made = self.call("POST", "/datasets/versions", json=ids | {"name": "SAMPLE Claims"})
        dataset = f"/datasets/versions/{made['id']}"
        settings = {"written_by": "people", "licence": "own", "split": "train"}
        body = {"digest": kept["digest"], "name": name, "settings": settings}
        job = self.call("POST", f"{dataset}/imports", json=body)["job_id"]
        self.until(lambda: self.call("GET", f"/core/jobs/{job}")["state"] == "succeeded")
        self.call("POST", f"{dataset}/split", json={"start_over": False, "preview": False})
        self.call("POST", f"{dataset}/overlaps/check")
        self.until(lambda: (self.call("GET", dataset).get("overlap") or {}).get("complete"))
        # The overlap check still writes for a moment, and the freeze says so and changes nothing.
        freeze = f"/api/v1{dataset}/freeze"
        self.until(lambda: self.client.post(freeze).status_code < 400, 30)
        self.overrule_the_fit_check(ids["line_id"])
        return ids | {"dataset_id": str(made["id"])}

    def overrule_the_fit_check(self, line_id: str) -> None:
        questions = ("narrowness", "facts", "form", "citation", "per_person", "rules")
        answers = dict.fromkeys(questions, "unknown")
        self.call("POST", "/fit/verdicts", json={"line_id": line_id, "answers": answers})
        next_week = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 24 * 3600))
        reason = {"kind": "other", "reason": "Made-up data for a test", "ends_on": next_week}
        body = {"line_id": line_id, "approver": "Sample Owner"} | reason
        self.call("POST", "/fit/overrides", json=body)

    def approve_the_dataset(self, ids: dict[str, str]) -> None:
        query = {"project_id": ids["project_id"]}
        self.client.get("/api/v1/training/options", params=query | {"line_id": ids["line_id"]})
        gates = self.call("GET", "/registry/gates", params=query | {"state": "open"})["items"]
        for gate in gates:
            path = f"/registry/gates/{gate['id']}"
            seen = self.call("GET", path)["seen"]
            answer = {"seen": seen, "approve": True, "reason": "Sample: I have read 20 rows"}
            self.call("POST", f"{path}/decision", json=answer)

    def train(self, ids: dict[str, str], model_id: str) -> str:
        """One real training, and the version that it makes."""
        self.approve_the_dataset(ids)
        settings = {
            "epochs": 3,
            "learning_rate": 0.01,  # A model of random weights has to learn everything.
            "batch_size": 8,
            "gradient_accumulation": 1,
            "max_length": 160,
            "gradient_checkpointing": False,
        }
        stage = {"method": "sft", "dataset_version_id": ids["dataset_id"], "settings": settings}
        choices = {
            "project_id": ids["project_id"],
            "line_id": ids["line_id"],
            "name": "SAMPLE Claims",
            "candidates": [{"model_id": model_id}],
            "stages": [stage],
        }
        plan = self.call("POST", "/training/plan", json=choices)
        assert not plan["blocked"], plan["blocked"]
        unusual = [one["field"] for it in plan["candidates"] for one in it["unusual"]]
        confirmed = [it["digest"] for it in plan["candidates"]]
        body = {"choices": choices, "confirmed": confirmed, "confirmed_unusual": unusual}
        run_id = self.call("POST", "/training/launches", json=body)["runs"][0]["id"]

        def is_done() -> bool:
            run = self.call("GET", f"/training/runs/{run_id}")
            assert run["state"] != "failed", run
            return bool(run["state"] == "succeeded")

        self.until(is_done)
        made = self.until(lambda: registry.get(Registry).find_by_run(run_id))
        return str(made.id)

    def spec_of(self, version: Version) -> RunSpec:
        assert version.run_id
        return registry.get(Training).get_run(version.run_id).spec

    # --- the part under test ------------------------------------------------------------

    def test(self, line_id: str, model_id: str) -> dict[str, Any]:
        """From the estimate to the result, over the routes that the page uses."""
        path = f"/catalogue/retests/lines/{line_id}"
        wanted = {"model_ids": [model_id], "tune": True}
        plan = self.call("POST", f"{path}/plan", json=wanted)
        assert plan["models"][0]["not_tested"] is None
        assert plan["models"][0]["not_tuned"] is None
        assert plan["models"][0]["tokens"]["rows"] == 400
        assert plan["models"][0]["training"]["high_seconds"] > 0
        body = wanted | {"seen_cost": plan["cost"]["high"]}
        started = self.call("POST", f"{path}/tests", json=body)

        def ended() -> dict[str, Any] | None:
            newest: dict[str, Any] = self.call("GET", path)["tests"][0]
            assert newest["id"] == started["id"]
            return newest if newest["ended_at"] else None

        found: dict[str, Any] = self.until(ended, 600)
        assert found["state"] == "succeeded", found
        return found


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[App]:
    monkeypatch.setenv("NX_TEST_SECRET_STORE", f"file:{tmp_path / 'secrets.json'}")
    data = tmp_path / "nx é"
    data.mkdir()
    Path(PACKS).mkdir(parents=True, exist_ok=True)
    (data / "packs").symlink_to(Path(PACKS).absolute(), target_is_directory=True)
    settings = Settings(data_dir=data, token="sample", allow_fakes=True, enable_modules=PARTS)
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings), BASE_URL, headers=headers) as client:
        evaluation: Any = registry.get(Evaluation)
        monkeypatch.setattr(evaluation, "assess", evaluation.gates.assess)
        yield App(client, tmp_path)


def test_two_tiny_models(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    app.install(PackKind.TRAINER)
    app.install(PackKind.MODEL_SERVER)
    old, new = app.tiny_model("SAMPLE Old", 2), app.tiny_model("SAMPLE New", 1)
    ids = app.line()
    line_id = ids["line_id"]
    test_set = {
        "line_id": line_id,
        "name": "SAMPLE Claims, test",
        "cases": [case(number) for number in range(OPEN_CASES + HIDDEN_CASES)],
        "grader_rule": "all",
        "blind_run_limit": 20,
    }
    test_set_id = app.call("POST", "/evaluation/test-sets", json=test_set)["id"]
    app.call("PUT", f"/evaluation/lines/{line_id}/frontier", json={"model_id": old})
    first = app.train(ids, old)

    versions = registry.get(Registry)
    first_version = versions.get(first)
    played = {line_id: first_version}
    monkeypatch.setattr(versions, "live", played.get)

    # 1. A model that nobody tuned knows nothing, and a candidate is trained on it.
    kept = app.test(line_id, new)
    [model] = kept["models"]
    print(kept["headline"], kept["detail"])
    assert (kept["test_set_id"], kept["test_set_version"]) == (test_set_id, 1)
    assert model["untuned"]["cases"] == OPEN_CASES
    assert (model["untuned"]["passes"], model["untuned"]["difference"]) == (False, "worse")
    assert model["tuned"]["saw_blind"], "no rule refused the open part, so the hidden one counts"
    assert model["tuned"]["cases"] == OPEN_CASES + HIDDEN_CASES
    assert model["tuned"]["rate"] > 0.8
    assert kept["outcome"] == ("retune" if model["tuned"]["difference"] == "better" else "keep")
    candidate = versions.get(model["version_id"])
    assert candidate.base.model_id == new
    was, now = (app.spec_of(one) for one in (first_version, candidate))
    assert now.stages == was.stages, "the same data and the same choices"

    # 2. A model that can do the work without any tuning here: the first version, made into one.
    adapter = app.place / "adapter"
    adapter.mkdir()
    for file in first_version.files:
        if file.name.startswith("adapter"):
            with artifacts.open(file.digest) as kept_file:
                (adapter / file.name).write_bytes(kept_file.read())
    merge = Path(__file__).with_name("merge_adapter.py")
    clever = app.place / "SAMPLE Clever"
    app.python(PackKind.TRAINER, merge, app.place / "SAMPLE Old", adapter, clever)
    stopped = app.test(line_id, app.bring(clever))
    print(stopped["headline"], stopped["detail"])
    [model] = stopped["models"]
    assert model["untuned"]["passes"] is True, model["untuned"]["why"]
    assert stopped["outcome"] == "stop_tuning"
    assert stopped["headline"] == "SAMPLE Clever is good enough without tuning."
    assert model["training_run_id"] is None, "so nothing was trained"

    # 3. Nothing went live, and nobody was asked to release anything.
    statuses = {it.status for it in versions.list_versions(line_id=line_id).items}
    assert statuses == {VersionStatus.CANDIDATE}
    gates = app.call("GET", "/registry/gates", params={"project_id": ids["project_id"]})["items"]
    assert "promotion" not in {gate["kind"] for gate in gates}
    assert not versions.can_serve(candidate.id).allowed

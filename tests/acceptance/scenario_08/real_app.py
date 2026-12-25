"""The real app with the real add-on packs, for tests that train and ask tiny models.

`catalogue/tests/test_retests_real.py`, `distill/tests/test_repair_real.py` and
`distill/tests/test_several_real.py` load this file. It only uses the API and the contracts. `make_model.py` and `teach_model.py` beside it make the models.
Models and claims are made up.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.registry import Registry
from nx_engine.core import registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.testing import BASE_URL

HERE = Path(__file__).parent
ROOT = HERE.parents[2]
CLAIMS = ROOT / "docs" / "api" / "examples" / "sample-claims.jsonl"
APACHE = ROOT / "engine/nx_engine/modules/catalogue/tests/licence_texts/apache-2.0.txt"
PACKS = os.environ.get("NX_PACK_FOLDER", "")
"""Keeps the add-on packs. An empty folder is fine: the app then loads about 1 GB."""
CAN_RUN = os.environ.get("NX_PACK_TESTS") == "1" and bool(PACKS)
WHY_NOT = "set NX_PACK_TESTS=1 and NX_PACK_FOLDER"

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

    def make(self, name: str, seed: int) -> None:
        self.python(PackKind.MODEL_SERVER, HERE / "make_model.py", self.place / name, seed)

    def tiny_model(self, name: str, seed: int) -> str:
        self.make(name, seed)
        return self.bring(self.place / name)

    def teach(self, name: str, answer: str, prompts: Path) -> None:
        """The tiny model answers everything with these words, before it is in the catalogue."""
        self.python(PackKind.TRAINER, HERE / "teach_model.py", self.place / name, answer, prompts)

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

    def test_set(self, line_id: str) -> str:
        cases = [case(number) for number in range(OPEN_CASES + HIDDEN_CASES)]
        about = {"name": "SAMPLE Claims, test", "grader_rule": "all", "blind_run_limit": 20}
        body = {"line_id": line_id, "cases": cases} | about
        return str(self.call("POST", "/evaluation/test-sets", json=body)["id"])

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
        self.approve_all(ids["project_id"])

    def approve_all(self, project_id: str) -> None:
        """A person says yes to every decision that waits."""
        query = {"project_id": project_id}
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
            "epochs": 10,
            "learning_rate": 0.005,  # A model of random weights has to learn everything.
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

    def distil(self, ids: dict[str, str], **choices: Any) -> dict[str, Any]:
        """From the plan to the end, with a person who says yes to every decision. `plan` and
        `path` are in the answer too."""
        settings = {
            "epochs": 3,
            "learning_rate": 0.01,  # A tiny model has to learn everything.
            "batch_size": 8,
            "gradient_accumulation": 1,
            "gradient_checkpointing": False,
        }
        body = {
            "project_id": ids["project_id"],
            "line_id": ids["line_id"],
            "budget": {"amount": "5.00", "currency": "USD"},
            "longest_answer": 32,
            "settings": settings | choices.pop("settings", {}),
        } | choices
        plan = self.call("POST", "/distill/plan", json=body)
        assert plan["can_start"], plan["problems"]
        body = {"choices": body, "confirmed": plan["digest"]}
        path = f"/distill/runs/{self.call('POST', '/distill/runs', json=body)['id']}"

        def ended() -> dict[str, Any] | None:
            run: dict[str, Any] = self.call("GET", path)
            if run["state"] == "paused" and run["code"] == "registry.gate_open":
                self.approve_all(ids["project_id"])
                return None
            assert run["state"] not in ("paused", "failed", "cancelled"), run
            return run if run["state"] == "succeeded" else None

        done: dict[str, Any] = self.until(ended, 1_200)
        return done | {"plan": plan, "path": path}


@contextmanager
def running(place: Path, modules: Collection[str]) -> Iterator[App]:
    """`modules` are parts that the app has not switched on yet."""
    data = place / "nx é"
    data.mkdir()
    Path(PACKS).mkdir(parents=True, exist_ok=True)
    (data / "packs").symlink_to(Path(PACKS).absolute(), target_is_directory=True)
    settings = Settings(
        data_dir=data, token="sample", allow_fakes=True, enable_modules=frozenset(modules)
    )
    headers = {"Authorization": f"Bearer {settings.token}"}
    with (
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{place / 'secrets.json'}"),
        TestClient(create_app(settings), BASE_URL, headers=headers) as client,
    ):
        yield App(client, place)

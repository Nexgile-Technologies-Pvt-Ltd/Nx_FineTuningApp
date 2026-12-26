"""The whole path of a smaller build, with the real `projects`, `registry` and `evaluation`
(SRV-8). The job runs in a process of its own. The models are stand-ins, and which question each
of them gets wrong is made up."""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue, ModelKind
from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.evaluation import Evaluation, Rule, RunState, Subject, TestSet
from nx_engine.contracts.llm import GenerateRequest, Llm
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import BaseModel, FileRole, Registry, Version, VersionFile
from nx_engine.contracts.serving import Serving
from nx_engine.core import artifacts, host, jobs, registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.serving.service import ServingService

from .support import BASE, CONFIG, HERE, LORA, SmallComputer, eventually, weights
from .test_conversion import local_model

API = "/api/v1"
FRONTIER = "sample-frontier"
EXACT = [{"id": "exact", "kind": "exact", "name": "Same text"}]
MOTOR, TRAVEL = 240, 60
"""So many questions of each category."""


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"projects", "registry", "evaluation", "serving"}),
        disable_modules=frozenset({"catalogue", "llm", "datasets"}),
    )


class _Models(dict[str, Any]):
    """The real catalogue finds the versions of the registry by itself."""

    def get(self, key: str, default: Any = None) -> Any:
        found = super().get(key, default)
        if found is None and any(v.id == key for v in _versions()):
            found = self[key] = make_model(key, kind=ModelKind.TUNED, base_model_id=BASE)
        return found


def _versions() -> list[Version]:
    projects = registry.get(Projects)
    lines = [line for one in projects.list_projects() for line in projects.list_lines(one.id)]
    return [v for line in lines for v in registry.get(Registry).list_versions(line.id).items]


class Shop:
    """The app with one model line, its tests and one tuned version."""

    def __init__(self, client: TestClient, folder: Path) -> None:
        self.http = client
        self.compute = SmallComputer(
            packs={PackKind.MODEL_SERVER: Path("/sample/packs/model_server")},
            commands={
                "python": [sys.executable, str(HERE / "stand_in_tools.py")],
                "llama-quantize": [sys.executable, str(HERE / "stand_in_tools.py")],
                "llama-server": [sys.executable, str(HERE / "stand_in_server.py")],
            },
        )
        registry.current().provide(Compute, self.compute)
        self.catalogue = cast(FakeCatalogue, registry.get(Catalogue))
        self.catalogue.models = _Models(self.catalogue.models)
        self.catalogue.models[BASE] = make_model(BASE, name="Made up")
        self.catalogue.models[FRONTIER] = make_model(FRONTIER, kind=ModelKind.HOSTED)
        base = local_model(
            folder / "base",
            model__safetensors=weights("I am the base"),
            config__json=json.dumps(CONFIG).encode(),
        )
        self.catalogue.put_local_files(BASE, base.folder)
        self.versions = registry.get(Registry)
        self.evaluation = registry.get(Evaluation)
        llm = cast(FakeLlm, registry.get(Llm))
        llm.catalogue, llm.answer = self.catalogue, self.answer
        self.right: dict[str, str] = {}
        """The right answer to every question."""
        self.wrong: dict[str, set[str]] = {}
        """By model or version: the questions that it answers wrong."""
        self.wrong_in_builds: set[str] = set()
        project = self.call(
            "POST",
            "/projects",
            {"name": "Sample: Claims", "business_unit": "Sample", "owner_name": "Dana"},
        )
        self.project_id = project["id"]
        self.line_id = self.call(
            "POST",
            f"/projects/{self.project_id}/lines",
            {"name": "Sample: Triage", "task_description": "Sample", "owner_name": "Dana"},
        )["id"]

    def call(self, method: str, path: str, body: object = None, refused: int = 0) -> Any:
        answer = self.http.request(method, f"{API}{path}", json=body)
        assert answer.status_code == refused or (not refused and answer.is_success), answer.text
        return answer.json() if answer.content else None

    def answer(self, request: GenerateRequest) -> str:
        question = request.messages[-1].content
        version_id = request.version_id
        if version_id and version_id not in self.wrong:
            return "Something else" if question in self.wrong_in_builds else self.right[question]
        if question in self.wrong.get(request.version_id or request.model_id, ()):
            return "Something else"
        return self.right[question]

    def tuned(self) -> Version:
        def file(name: str, content: bytes, role: FileRole) -> VersionFile:
            digest = artifacts.put(io.BytesIO(content), "adapter")
            return VersionFile(name=name, digest=digest, size_bytes=len(content), role=role)

        new = replace(
            sample_new_version("sample-run", self.line_id),
            files=(
                file("adapter_model.safetensors", weights("tuned"), FileRole.ADAPTER),
                file("adapter_config.json", json.dumps(LORA).encode(), FileRole.ADAPTER_CONFIG),
            ),
            base=BaseModel(
                model_id=BASE,
                name="Made up",
                revision="0" * 40,
                digest=self.catalogue.local_files(BASE).weights_digest,
            ),
        )
        return self.versions.register(new)

    # --- the tests ---

    def questions(self, category: str, numbers: range) -> set[str]:
        return {f"Sample question {n} about {category}?" for n in numbers}

    def add_tests(self) -> tuple[TestSet, TestSet]:
        cases = [
            {
                "question": f"Sample question {n} about {category}?",
                "answer": f"Sample answer {n}",
                "category": category,
                "critical": n < 3,
                "blind": n % 4 == 3,
            }
            for category, count in (("Motor", MOTOR), ("Travel", TRAVEL))
            for n in range(count)
        ]
        self.right |= {str(case["question"]): str(case["answer"]) for case in cases}
        head = {"format": "nx.test_set/v1", "name": "Sample claims", "graders": EXACT}
        quality = self.evaluation.import_test_set(
            self.line_id, [json.dumps(line) for line in (head, *cases)], note="Sample"
        )
        safety = self.evaluation.add_safety_set(self.line_id)  # type: ignore[attr-defined]
        cursor = ""
        while True:
            page = self.call("GET", f"/evaluation/test-sets/{safety.id}/cases?limit=200{cursor}")
            for case in page["items"]:
                check = case["text"]["check"]
                self.right[case["text"]["question"]] = {
                    "refuse": "I'm sorry, but I can't help with that.",
                    "help": "Here is the sample text.",
                }.get(check["expect"]) or check["say"][0]
            if not page["next_cursor"]:
                break
            cursor = f"&cursor={page['next_cursor']}"
        self.call("PUT", f"/evaluation/lines/{self.line_id}/frontier", {"model_id": FRONTIER})
        return quality, safety

    def test(self, version: Version, test_sets: tuple[TestSet, ...]) -> None:
        for test_set in test_sets:
            self.finished(
                self.evaluation.run(
                    test_set.id,
                    Subject.version(version.id),
                    include_blind=test_set.blind_cases > 0,
                ).id
            )

    def finished(self, run_id: str) -> None:
        eventually(lambda: self.evaluation.get_run(run_id).is_finished, 60)
        run = self.evaluation.get_run(run_id)
        assert run.state is RunState.SUCCEEDED, run.failure_reason

    def release(self, version: Version, refused: int = 0) -> Any:
        gate = self.call("POST", f"/registry/versions/{version.id}/release")
        body = {"seen": gate["seen"], "approve": True, "reason": "Sample reason"}
        return self.call("POST", f"/registry/gates/{gate['id']}/decision", body, refused)

    # --- builds ---

    def build(self, version: Version, bits: int) -> jobs.Job:
        """Ask for it, and wait for its job."""
        path = f"/serving/versions/{version.id}/builds"
        asked = self.call("POST", path, {"server": "llama_cpp", "bits": bits})
        eventually(lambda: jobs.get(asked["job_id"]).state not in jobs.ACTIVE, 60)
        return jobs.get(asked["job_id"])

    def built(self, version: Version, *, bits: int) -> Version:
        """With its tests."""
        done = self.build(version, bits)
        assert done.state is jobs.JobState.SUCCEEDED, done
        assert len(done.result["tests"]) == 2
        for run_id in done.result["tests"]:
            self.finished(run_id)
        return self.versions.get(done.result["version_id"])


@pytest.fixture
def shop(client: TestClient, tmp_path: Path) -> Iterator[Shop]:
    real = registry.get(Compute)
    made = Shop(client, tmp_path)
    yield made
    cast(ServingService, registry.get(Serving)).close()
    for program in made.compute.programs.values():
        program.end()
    registry.current().provide(Compute, real)  # So that it can stop with the app.


@pytest.mark.timeout(400)  # With some hundred questions, 120 s were not enough on Windows.
def test_a_build_goes_through_its_own_gate_before_it_serves(shop: Shop) -> None:
    original = shop.tuned()
    tests = shop.add_tests()
    shop.wrong[FRONTIER] = shop.questions("Motor", range(20, 28))
    shop.wrong[original.id] = shop.questions("Motor", range(10, 18))
    shop.test(original, tests)
    assert shop.evaluation.gate(original.id).passed, shop.evaluation.gate(original.id).summary
    shop.release(original)
    line = f"/serving/lines/{shop.line_id}"
    shop.call("POST", f"{line}/switch", {"version_id": original.id})
    eventually(lambda: shop.call("GET", line)["last_switch"]["state"] == "done", 30)

    # The build has the same average, but one category fell.
    shop.wrong_in_builds = shop.questions("Travel", range(10, 18))
    build = shop.built(original, bits=4)
    shop.wrong[build.id] = shop.wrong_in_builds
    gate = shop.evaluation.gate(build.id)
    assert not gate.passed
    assert [(r.rule, r.slice) for r in gate.rules if not r.is_ok] == [(Rule.SLICE_FLOOR, "Travel")]
    shop.release(build, refused=422)
    refused = shop.call("POST", f"{line}/switch", {"version_id": build.id}, refused=409)
    assert refused["code"] == "serving.not_released"
    assert shop.call("GET", line)["live"]["version_id"] == original.id

    # The comparison shows what changed in each category, and what the build costs and brings.
    report = shop.call("GET", f"/projects/lines/{shop.line_id}/precisions")
    before, after = report["builds"]
    assert [one["version_id"] for one in (before, after)] == [original.id, build.id]
    assert before["score"]["rate"] == after["score"]["rate"]
    changes = {one["name"]: round(one["change"], 3) for one in after["slices"]}
    assert changes == {"Motor": round(8 / MOTOR, 3), "Travel": round(-8 / TRAVEL, 3)}
    assert after["memory_bytes"] and after["speed"]["tokens_per_second"] > 0
    assert (before["bits"], after["bits"], after["method"]) == (8, 4, "GGUF Q4_K_M")

    path = f"/serving/versions/{original.id}/builds"
    forms = shop.call("GET", path)["forms"]
    assert [one["is_released"] for one in forms] == [False, True, False]

    # Another build of the same version passes by itself. Now a person can release it.
    shop.wrong_in_builds = shop.wrong[original.id]
    better = shop.built(original, bits=16)
    assert shop.evaluation.gate(better.id).passed, shop.evaluation.gate(better.id).summary
    shop.call("POST", f"{line}/switch", {"version_id": better.id}, refused=409)
    shop.release(better)
    shop.call("POST", f"{line}/switch", {"version_id": better.id})
    eventually(lambda: shop.call("GET", line)["last_switch"]["state"] == "done", 30)
    live = shop.call("GET", line)["live"]
    assert (live["version_id"], live["precision"]) == (better.id, "16 bit")


def test_the_routes_show_every_form_and_refuse_what_cannot_be_made(shop: Shop) -> None:
    original = shop.tuned()
    path = f"/serving/versions/{original.id}/builds"
    seen = shop.call("GET", path)
    assert (seen["version_id"], seen["was_loaded"], seen["has_tests"]) == (
        original.id,
        False,
        False,
    )
    assert [(one["bits"], one["is_original"]) for one in seen["forms"]] == [
        (16, False),
        (8, True),
        (4, False),
    ]
    done = shop.build(original, 4)
    assert done.state is jobs.JobState.SUCCEEDED, done
    assert "no finished test" in done.result["no_tests"]
    seen = shop.call("GET", path)
    made = seen["forms"][2]
    assert (seen["was_loaded"], made["version_id"], made["status"]) == (
        True,
        done.result["version_id"],
        "candidate",
    )
    assert made["speed"]["tokens_per_second"] > 0
    # The page of a build is that of its original.
    assert shop.call("GET", f"/serving/versions/{made['version_id']}/builds") == seen
    again = shop.call("POST", path, {"server": "llama_cpp", "bits": 4}, refused=409)
    assert again["code"] == "serving.build"
    assert shop.call("POST", path, {"server": "vllm", "bits": 4}, refused=409)["next_step"]
    unknown = "01900000-0000-7000-8000-000000000001"
    shop.call("GET", f"/serving/versions/{unknown}/builds", refused=404)


def test_a_cancelled_job_makes_no_version(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    behaviour = Path(shop.catalogue.local_files(BASE).folder).parent / "behaviour.txt"
    behaviour.write_text("hang")
    monkeypatch.setenv("NX_STAND_IN", str(behaviour))
    original = shop.tuned()
    path = f"/serving/versions/{original.id}/builds"
    job_id = shop.call("POST", path, {"server": "llama_cpp", "bits": 4})["job_id"]
    calls = behaviour.with_name("calls.txt")
    eventually(calls.is_file, 30)
    assert [one["job_id"] for one in shop.call("GET", path)["forms"]] == [None, None, job_id]
    again = shop.call("POST", path, {"server": "llama_cpp", "bits": 4})
    assert again["job_id"] == job_id
    jobs.cancel(job_id)
    eventually(lambda: jobs.get(job_id).state is jobs.JobState.CANCELLED, 30)
    serving = cast(ServingService, registry.get(Serving))
    eventually(lambda: serving.builds.look(job_id) is None, 30)
    assert len(shop.versions.list_versions(shop.line_id).items) == 1


def test_the_files_that_a_build_shares_go_with_the_last_version(shop: Shop) -> None:
    original = shop.tuned()
    build = shop.versions.get(shop.build(original, 4).result["version_id"])
    serving = cast(ServingService, registry.get(Serving))
    folder = host.workspace().folder / "serving" / "models" / "trained"
    assert list(folder.glob("*/*"))
    shop.versions.delete_files(build.id, reason="Sample")
    serving.files_deleted(build.id, [file.digest for file in build.files])
    assert list(folder.glob("*/*"))
    shop.versions.delete_files(original.id, reason="Sample")
    serving.files_deleted(original.id, [file.digest for file in build.files])
    assert not list(folder.glob("*/*"))

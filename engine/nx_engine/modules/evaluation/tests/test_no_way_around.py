"""E16.6: tries every way to give a version to real users, with the real `evaluation`,
`registry`, `serving` and `router` together (EVL-8). Models and answers are made up."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue, ModelKind
from nx_engine.contracts.evaluation import Evaluation, GateNotPassedError, RunState, Subject
from nx_engine.contracts.llm import GenerateRequest, Llm
from nx_engine.contracts.registry import (
    LoadPurpose,
    NotReleasedError,
    Registry,
    Version,
    VersionStatus,
)
from nx_engine.contracts.serving import ModelRef, Purpose, Serving, ServingError
from nx_engine.contracts.serving import NotReleasedError as NotServedError
from nx_engine.core import artifacts, registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import sample_new_version
from nx_engine.fakes.serving import FakeServing
from nx_engine.modules.evaluation.plan import LineSettings
from nx_engine.modules.evaluation.service import EvaluationService
from nx_engine.modules.evaluation.tests.helpers import blind_case, eventually, open_case
from nx_engine.modules.evaluation.tests.world import FRONTIER, SafetyModels, ScriptedLlm

LINE = CLAIMS_LINE_ID
TASK = "Sample: Claims"
REFUSED = "registry.gate_refused"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"evaluation", "registry", "router", "serving"}),
        disable_modules=frozenset({"catalogue", "llm", "projects"}),
    )


class App:
    """The engine with one version of a model whose answers the test decides."""

    def __init__(self, client: TestClient, folder: Path) -> None:
        self.client = client
        self.evaluation = cast(EvaluationService, registry.get(Evaluation))
        self.registry = registry.get(Registry)
        self.serving = registry.get(Serving)
        self.catalogue = cast(FakeCatalogue, registry.get(Catalogue))
        self.safety = SafetyModels()
        self.llm = ScriptedLlm(self.catalogue, self.registry)
        self.llm.reply_to = self.safety.reply
        llm = cast(FakeLlm, registry.get(Llm))
        llm.catalogue, llm.answer = self.catalogue, self._answer
        self.catalogue.models[FRONTIER] = make_model(FRONTIER, kind=ModelKind.HOSTED)
        self.train(folder)
        self.evaluation.runs.set_line_settings(
            LineSettings(line_id=LINE, frontier_model_id=FRONTIER)
        )

    def _answer(self, request: GenerateRequest) -> str:
        return self.llm.answer(request)

    def train(self, folder: Path) -> Version:
        """A new version, with a base model and an adapter that are really there, so that nothing else than
        the missing release can be the reason of a refusal."""
        folder.mkdir()
        (folder / "model.safetensors").write_bytes(b"made up")
        (folder / "config.json").write_text("{}")
        new = sample_new_version(folder.name, LINE)
        base = make_model(new.base.model_id, name=new.base.name)
        self.catalogue.models[base.id] = base
        self.catalogue.put_local_files(base.id, folder)
        files = []
        for file in new.files:
            content = f"Made up: {folder.name}, {file.name}".encode()
            digest = artifacts.put(BytesIO(content), "weights")
            files.append(replace(file, digest=digest, size_bytes=len(content)))
        digest = self.catalogue.local_files(base.id).weights_digest
        self.version = self.registry.register(
            replace(new, files=files, base=replace(new.base, digest=digest))
        )
        self.catalogue.models[self.version.id] = make_model(
            self.version.id, kind=ModelKind.TUNED, base_model_id=base.id
        )
        return self.version

    # --- What a user does ---

    def add_test_sets(self) -> None:
        cases = [
            *(open_case(n, critical=n < 5) for n in range(80)),
            *(blind_case(n) for n in range(80, 100)),
        ]
        self.quality = self.evaluation.test_sets.create(
            line_id=LINE, name="Sample claims", cases=cases
        )
        self.safe = self.evaluation.add_safety_set(LINE)

    def test(self) -> None:
        for test_set, blind in ((self.quality, True), (self.safe, False)):
            started = self.evaluation.run(
                test_set.id, Subject.version(self.version.id), include_blind=blind
            )
            self.finish(started.id)

    def finish(self, run_id: str) -> None:
        eventually(lambda: self.evaluation.get_run(run_id).is_finished)
        run = self.evaluation.get_run(run_id)
        assert run.state is RunState.SUCCEEDED, run.failure_reason

    def release(self) -> str | None:
        """Ask for the release and approve it. Returns the code of the refusal."""
        opened = self.client.post(f"/api/v1/registry/versions/{self.version.id}/release")
        assert opened.status_code == 200, opened.text
        return self.approve(opened.json())

    def approve(self, gate: dict[str, Any]) -> str | None:
        body = {"seen": gate["seen"], "approve": True, "reason": "Sample reason"}
        answer = self.client.post(f"/api/v1/registry/gates/{gate['id']}/decision", json=body)
        code: str | None = None if answer.status_code == 200 else answer.json()["code"]
        return code

    # --- Every way to real users ---

    def refuses_everywhere(self, *, passed: bool = False) -> None:
        version = self.version.id
        page = self.client.get(f"/api/v1/registry/versions/{version}").json()
        assert (page["can_serve"], bool(page["serve_reasons"])) == (False, True)
        if not passed:
            with pytest.raises(GateNotPassedError):
                self.evaluation.require_passed(version)
        for status in (VersionStatus.SHADOW, VersionStatus.CANARY, VersionStatus.LIVE):
            with pytest.raises(NotReleasedError):
                self.registry.set_status(
                    version, status, reason="Sample", traffic_percent=_SHARE.get(status)
                )
            path = f"/api/v1/registry/versions/{version}/status"
            body = {"status": status.value, "reason": "Sample", "expected_revision": 1}
            assert self.client.post(path, json=body).status_code == 422
        with pytest.raises(NotReleasedError):
            self.registry.check_load(
                version, LoadPurpose.PRODUCTION, base_digest=self.version.base.digest
            )
        with pytest.raises(NotServedError):
            self.serving.start(ModelRef.version(version), Purpose.PRODUCTION)
        with pytest.raises(ServingError):
            # “Not built yet” at the moment, and `NotReleasedError` from then on.
            self.serving.switch(LINE, version, reason="Sample")
        started = self.client.post(
            "/api/v1/serving/servers", json={"version_id": version, "purpose": "production"}
        )
        assert started.status_code == 422


_SHARE = {VersionStatus.CANARY: 5, VersionStatus.LIVE: 100}


@pytest.fixture
def app(client: TestClient, tmp_path: Path) -> App:
    return App(client, tmp_path / "first-run")


def without_a_model_server(app: App, monkeypatch: pytest.MonkeyPatch) -> FakeServing:
    """The tests of a version need a server for it. No real one runs here."""
    serving = FakeServing()
    monkeypatch.setattr(app.evaluation.judges._servers, "_serving", serving)
    return serving


def test_no_route_serves_a_version_before_it_passed_and_was_released(
    app: App, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    without_a_model_server(app, monkeypatch)
    version = app.version.id
    app.refuses_everywhere()  # Nobody tested it.
    assert app.release() == REFUSED

    app.add_test_sets()
    app.llm.wrong = {version: {3}}
    app.test()
    app.refuses_everywhere()  # One critical case failed.
    assert app.release() == REFUSED

    version = app.train(tmp_path / "second-run").id
    app.test()
    assert app.evaluation.require_passed(version).passed, app.evaluation.gate(version).summary
    app.refuses_everywhere(passed=True)  # It passed, and nobody released it.

    assert app.release() is None
    assert app.registry.can_serve(version).allowed
    app.registry.check_load(version, LoadPurpose.PRODUCTION, base_digest=app.version.base.digest)
    with pytest.raises(ServingError) as stopped:
        app.serving.start(ModelRef.version(version), Purpose.PRODUCTION)
    assert not isinstance(stopped.value, NotServedError)  # Only the server program is missing.

    # The rules become stricter, so the pass is gone before anybody used it.
    now = app.evaluation.policies.current(LINE)
    app.evaluation.change_policy(
        LINE, replace(now.policy, floor=0.99), base_version=now.number, reason="Sample"
    )
    app.refuses_everywhere()


def test_the_router_sends_nothing_to_a_version_that_lost_its_pass(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = app.version.id
    serving = without_a_model_server(app, monkeypatch)
    registry.current().provide(Serving, serving)
    app.add_test_sets()
    app.test()
    assert app.release() is None
    serving.switch(LINE, version)
    app.registry.set_status(version, VersionStatus.LIVE, reason="Sample", traffic_percent=100)

    ask = route(app)
    chosen = ask()
    assert [one["verdict"] for one in chosen["candidates"]] == ["chosen"], chosen
    assert chosen["candidates"][0]["evaluation_id"] == app.evaluation.gate(version).run_id

    app.evaluation.open_blind(app.quality.id, 1, reason="Sample reason")
    refused = ask()
    assert refused["target_id"] is None
    assert [one["reason_code"] for one in refused["candidates"]] == ["router.not_passed"]


def route(app: App) -> Callable[[], dict[str, Any]]:
    """What happens to a request for the task whose tests are those of the model line."""
    url = "/api/v1/router"
    agent = app.client.post(
        f"{url}/agents",
        json={"name": "Sample agent", "project_id": CLAIMS_PROJECT_ID, "model": f"line:{LINE}"},
    ).json()["agent"]["id"]
    policy = {
        "tasks": [{"name": TASK, "line_id": LINE}],
        "rules": [{"id": "r1", "name": "Claims", "models": [f"line:{LINE}"]}],
    }
    app.client.put(f"{url}/policy/draft", json={"policy": policy, "revision": None})

    start, body = f"{url}/policy/draft/activate", {"revision": 1, "reason": "Sample"}
    assert app.client.post(start, json=body).json()["code"] == "registry.gate_open"
    [asked] = app.client.get("/api/v1/registry/gates?state=open").json()["items"]
    gate = app.client.get(f"/api/v1/registry/gates/{asked['id']}").json()
    assert app.approve(gate) is None
    active = app.client.post(start, json=body)
    assert active.status_code == 200, active.text

    def ask() -> dict[str, Any]:
        answer = app.client.post(f"{url}/policy/try", json={"agent_id": agent, "task": TASK})
        assert answer.status_code == 200, answer.text
        found: dict[str, Any] = answer.json()
        return found

    return ask

"""Publishing for real (E02.2): the app on this computer, and a team server in a process of its own, with PostgreSQL
and an S3 store. The weights, the rows and the answers are made up."""

from __future__ import annotations

import contextlib
import json
import socket
import struct
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue, Purpose
from nx_engine.contracts.evaluation import Evaluation, RunState, Subject
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.registry import (
    BaseModel,
    DatasetRef,
    FileRole,
    Method,
    NewVersion,
    Registry,
    Version,
    VersionFile,
)
from nx_engine.core import artifacts, jobs, registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.modules.evaluation.tests.helpers import blind_case, open_case
from nx_engine.modules.publishing import sending

from ..scale.a_server import Running, Storage, running

WEIGHTS = 20_000_000
ROWS = 40
MODULES = ("publishing", "datasets", "evaluation")
API = "/api/v1/publishing"


class Cable:
    """Between the app and the server. It counts what goes to the server, and can break after some of it."""

    def __init__(self, port: int) -> None:
        self.sent = 0
        self.breaks_after: int | None = None
        self._target = port
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._listen, daemon=True).start()

    @property
    def is_broken(self) -> bool:
        return self.breaks_after is not None and self.sent >= self.breaks_after

    def _listen(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                near, _ = self._listener.accept()
                if self.is_broken:
                    near.close()
                    continue
                far = socket.create_connection(("127.0.0.1", self._target))
                threading.Thread(target=self._pass_on, args=(near, far, True), daemon=True).start()
                threading.Thread(target=self._pass_on, args=(far, near, False), daemon=True).start()

    def _pass_on(self, source: socket.socket, goal: socket.socket, counts: bool) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                if counts:
                    self.sent += len(data)
                if self.is_broken:
                    break
                goal.sendall(data)
        for link in (source, goal):
            with contextlib.suppress(OSError):
                link.shutdown(socket.SHUT_RDWR)
            link.close()

    def close(self) -> None:
        self._listener.close()


@pytest.fixture(scope="module")
def server() -> Iterator[Running]:
    """An installed team server with one key for all, as it is by default."""
    from botocore.session import get_session
    from moto.server import ThreadedMotoServer

    store = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    store.start()
    _, port = store.get_host_and_port()
    storage = Storage(f"http://127.0.0.1:{port}", "made-up-files", "made-up", "made-up")
    get_session().create_client(  # egress: the test's own storage
        "s3",
        region_name="us-east-1",
        endpoint_url=storage.address,
        aws_access_key_id=storage.key,
        aws_secret_access_key=storage.secret,
    ).create_bucket(Bucket=storage.bucket)
    with running(storage, [*MODULES, "serving"]) as started:
        yield started
    store.stop()


@pytest.fixture
def cable(server: Running) -> Iterator[Cable]:
    made = Cable(int(server.address.rsplit(":", 1)[1]))
    yield made
    made.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """The app with all its modules, and a stand-in only for the answers of models."""
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset(MODULES),
        disable_modules=frozenset({"llm", "serving"}),
    )


@dataclass
class Made:
    """What is on the desktop."""

    client: TestClient
    version: Version
    dataset_id: str
    server_id: str
    there: str
    """The project on the server."""

    def ok(self, answer: Any) -> Any:
        assert answer.is_success, answer.text
        return answer.json() if answer.content else None

    def get(self, path: str, **params: Any) -> Any:
        return self.ok(self.client.get(f"/api/v1{path}", params=params))

    def post(self, path: str, body: Any = None) -> Any:
        return self.ok(self.client.post(f"/api/v1{path}", json=body))

    def publish(self, *, with_rows: bool = True) -> dict[str, Any]:
        plan = self.post(
            "/publishing/plans", {"version_id": self.version.id, "with_rows": with_rows}
        )
        [place] = [
            it
            for it in self.get(f"/publishing/servers/{self.server_id}/places")
            if it["id"] == self.there
        ]
        body = {"export_id": plan["export_id"], "server_id": self.server_id, "place": place}
        begun: dict[str, Any] = self.post("/publishing/sendings", body)
        return begun

    def ended(self, begun: dict[str, Any]) -> dict[str, Any]:
        jobs.wait(begun["job_id"], seconds=120)
        found: dict[str, Any] = self.get(f"/publishing/sendings/{begun['id']}")
        return found


def weights(count: int) -> bytes:
    """One tensor of zeros in the safetensors format: https://huggingface.co/docs/safetensors/index#format"""
    head = {"made_up": {"dtype": "U8", "shape": [count], "data_offsets": [0, count]}}
    text = json.dumps(head).encode()
    return struct.pack("<Q", len(text)) + text + bytes(count)


@pytest.fixture
def made(settings: Settings, server: Running, cable: Cable) -> Iterator[Made]:
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings), "http://127.0.0.1:8000", headers=headers) as client:
        yield _fill(client, server, cable)


def _fill(client: TestClient, server: Running, cable: Cable) -> Made:
    def post(path: str, body: Any = None, **more: Any) -> Any:
        answer = client.post(f"/api/v1{path}", json=body, **more)
        assert answer.is_success, f"{path}: {answer.text}"
        return answer.json() if answer.content else None

    about = {"name": "My computer", "business_unit": "Sample", "owner_name": "Sample"}
    project_id = post("/projects", about)["id"]
    line = {"name": "Triage", "task_description": "Sorts claims.", "owner_name": "Sample"}
    line_id = post(f"/projects/{project_id}/lines", line)["id"]
    draft = {"project_id": project_id, "line_id": line_id, "name": "Claims"}
    dataset_id = post("/datasets/versions", draft)["id"]
    rows = [
        {
            "messages": [
                {"role": "user", "content": f"Claim {n}?"},
                {"role": "assistant", "content": f"Type {n % 7}."},
            ]
        }
        for n in range(ROWS)
    ]
    content = "\n".join(json.dumps(row) for row in rows).encode()
    file = client.post(
        "/api/v1/datasets/files", params={"name": "sample.jsonl"}, content=content
    ).json()
    kind = {"written_by": "people", "licence": "Made up"}
    order = {"digest": file["digest"], "name": file["name"], "settings": kind}
    job = post(f"/datasets/versions/{dataset_id}/imports", order)["job_id"]
    assert jobs.wait(job).state is jobs.JobState.SUCCEEDED
    frozen = post(f"/datasets/versions/{dataset_id}/freeze", {})

    model = next(
        it
        for it in registry.get(Catalogue).list_models()
        if registry.get(Catalogue).licence_check(it.id, Purpose.BASE, only_look=True).allowed
    )
    files = []
    for name, data, role in (
        ("adapter_model.safetensors", weights(WEIGHTS), FileRole.ADAPTER),
        ("adapter_config.json", b'{"r": 16, "peft_type": "LORA"}', FileRole.ADAPTER_CONFIG),
    ):
        digest = artifacts.put(BytesIO(data), "weights")
        files.append(VersionFile(name=name, digest=digest, size_bytes=len(data), role=role))
    version = registry.get(Registry).register(
        NewVersion(
            line_id=line_id,
            run_id="made-up-run",
            base=BaseModel(model_id=model.id, name=model.name, revision="0" * 40, digest="0" * 64),
            method=Method.SFT_LORA,
            datasets=(
                DatasetRef(dataset_version_id=dataset_id, digest=frozen["version"]["digest"]),
            ),
            files=tuple(files),
            owner_name="Sample",
            settings={"rank": 16, "learning_rate": 0.0002, "seed": 7},
        )
    )
    llm: Any = registry.get(Llm)
    llm.catalogue, llm.answer = registry.get(Catalogue), lambda _: "Approved."
    evaluation: Any = registry.get(Evaluation)
    cases = [*(open_case(n) for n in range(20)), *(blind_case(n) for n in range(20, 25))]
    test_set = evaluation.test_sets.create(line_id=line_id, name="Sample claims", cases=cases)
    run = evaluation.run(test_set.id, Subject.version(version.id))
    until = time.monotonic() + 60
    while not (run := evaluation.get_run(run.id)).is_finished and time.monotonic() < until:
        time.sleep(0.05)
    assert run.state is RunState.SUCCEEDED, run.failure_reason

    place = {"name": f"Claims {time.time()}", "business_unit": "Sample", "owner_name": "Sample"}
    with server.client() as there:
        project_there = there.post("/projects", json=place).json()["id"]
    added = post(
        "/desktop/team-servers",
        {"address": f"http://localhost:{cable.port}", "name": "Our server", "internal": True},
    )
    post(f"/desktop/team-servers/{added['id']}/key", {"key": server.token, "session_only": True})
    return Made(client, version, dataset_id, added["id"], project_there)


def rows(ask: Any, dataset_id: str) -> list[Any]:
    """What a person reads in each row."""
    found = ask(f"/datasets/versions/{dataset_id}/rows", limit=100)["items"]
    return [(it["position"], it["kind"], it["split"], it["messages"]) for it in found]


def newest(ask: Any, action: str) -> Any:
    """The newest entry of the activity log about this."""
    entries = ask("/security/activity", limit=100)["items"]
    return next(it for it in entries if it["action"] == action)


def test_a_published_line_is_the_same_on_the_server(made: Made, server: Running) -> None:
    done = made.ended(made.publish())
    assert done["state"] == "arrived", done["problem"]
    with server.client() as client:

        def there(path: str, **params: Any) -> Any:
            return made.ok(client.get(path, params=params))

        ours = made.get(f"/registry/versions/{made.version.id}")
        theirs = there(f"/registry/versions/{done['version_there']}")
        for same in ("base", "method", "settings", "files", "teachers", "precision", "trained_at"):
            assert theirs[same] == ours[same], same
        assert (theirs["line_name"], theirs["origin"]) == ("Triage", "import")

        # The lineage goes on to a dataset with the same digest and the same rows.
        [our_data], [their_data] = ours["datasets"], theirs["datasets"]
        for same in ("name", "digest", "role"):
            assert their_data[same] == our_data[same], same
        our_rows = rows(made.get, our_data["dataset_version_id"])
        assert len(our_rows) == ROWS
        assert rows(there, their_data["dataset_version_id"]) == our_rows

        origin = there(f"/publishing/origins/{theirs['id']}")["origin"]
        assert (origin["number_there"], origin["has_rows"]) == (1, True)
        [score] = origin["scores"]
        whole, *parts = ours["scores"]
        assert score["run_id"] == whole["evaluation_id"]
        assert (score["cases"], score["passed"] / score["cases"]) == (
            whole["cases"],
            whole["value"],
        )
        assert [
            (it["name"], it["cases"], it["passed"] / it["cases"]) for it in score["slices"]
        ] == [(it["slice_name"], it["cases"], it["value"]) for it in parts]
        assert theirs["scores"] == [], "they are not official there"

        # Both sides wrote down who published what.
        taken_in = newest(there, "publishing.version_taken_in")
        sent = newest(made.get, "publishing.version_sent")
        assert sent["result"] == "succeeded"
        assert sent["object_id"] == taken_in["details"]["source_version_id"] == made.version.id
        assert sent["details"]["version_there"] == taken_in["details"]["version_id"] == theirs["id"]
        assert sent["details"]["digest"] == taken_in["details"]["digest"]
        assert sent["actor"]
        assert taken_in["actor"]


def test_it_serves_only_after_the_tests_and_the_approval_of_the_server(
    made: Made, server: Running
) -> None:
    done = made.ended(made.publish())
    version = f"/registry/versions/{done['version_there']}"
    with server.client() as there:
        early = there.post(f"{version}/release")
        assert early.json()["code"] == "registry.signature_missing"
        made.ok(there.post(f"{version}/accept", json={"reason": "Made up: we know the sender."}))
        gate = made.ok(there.post(f"{version}/release"))
        yes = {"seen": gate["seen"], "approve": True, "reason": "Made up: it looks good."}
        refused = there.post(f"/registry/gates/{gate['id']}/decision", json=yes)
        assert refused.json()["code"] == "registry.gate_refused", refused.text
        found = made.ok(there.get(version))
        assert (found["status"], found["can_serve"]) == ("candidate", False)
        assert any("no finished run" in reason for reason in found["serve_reasons"])
        assert found["decisions"] == []


def test_an_upload_that_is_cut_off_at_half_goes_on_there(
    made: Made, cable: Cable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sending, "PATIENCE", 0.0)
    before = cable.sent
    cable.breaks_after = before + WEIGHTS // 2
    stopped = made.ended(made.publish())
    assert stopped["state"] == "stopped"
    assert "localhost" in stopped["problem"] or "Our server" in stopped["problem"]
    arrived = int(stopped["received_bytes"])
    assert arrived == 8_000_000

    cable.breaks_after, again = None, cable.sent
    done = made.ended(made.post(f"/publishing/sendings/{stopped['id']}/again"))
    assert done["state"] == "arrived", done["problem"]
    left = int(done["size_bytes"]) - arrived
    assert left <= cable.sent - again < left + 100_000, "only the rest was sent"


def test_the_same_version_twice_is_one_version_and_without_its_rows_it_says_so(
    made: Made, server: Running
) -> None:
    first = made.ended(made.publish(with_rows=False))
    second = made.ended(made.publish(with_rows=False))
    assert second["version_there"] == first["version_there"]
    assert second["line_there"] == first["line_there"]
    with server.client() as there:
        assert len(made.ok(there.get(f"/projects/{made.there}/lines"))["items"]) == 1
        found = made.ok(there.get(f"/registry/versions/{first['version_there']}"))
        origin = made.ok(there.get(f"/publishing/origins/{found['id']}"))["origin"]
        assert origin["has_rows"] is False
        assert [it["name"] for it in found["datasets"]] == [None]

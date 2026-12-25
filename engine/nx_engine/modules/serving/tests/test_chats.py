"""The test chat over its routes, with the real `llm` module and stand-ins for the programs."""

from __future__ import annotations

import io
import json
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue, Purpose
from nx_engine.contracts.compute import (
    Compute,
    ComputeRun,
    PackKind,
    RunState,
)
from nx_engine.contracts.datasets import Datasets, RowOrigin
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.registry import (
    TOPIC_FILES_DELETED,
    BaseModel,
    FileRole,
    Registry,
    Version,
    VersionFile,
)
from nx_engine.contracts.security import Security
from nx_engine.contracts.serving import Serving
from nx_engine.core import artifacts, events, registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.core.types import utc_now
from nx_engine.fakes import datasets as sample
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.registry import FakeRegistry, sample_new_version
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.serving.service import SERVER_KEY, ServingService
from nx_engine.testing import BASE_URL

from .support import CONFIG, HERE, LORA, SERVER, SmallComputer, eventually, weights
from .test_conversion import local_model

API = "/api/v1/serving"
BASE = "made-up-base"
SIDES = ("tuned", "base")


class Desk:
    """The app with one base model, and versions that say who they are."""

    def __init__(
        self, client: TestClient, folder: Path, compute: FakeCompute | None = None
    ) -> None:
        self.http = client
        self.folder = folder
        self.security = FakeSecurity()
        # The stand-in hands over an answer only as a whole, so an answer could not be stopped.
        self.security.egress = registry.get(Security).egress  # type: ignore[assignment]
        self.compute = compute or SmallComputer(
            packs={PackKind.MODEL_SERVER: Path("/sample/packs/model_server")},
            commands={
                "python": [sys.executable, str(HERE / "stand_in_tools.py")],
                "llama-server": [sys.executable, str(HERE / "stand_in_server.py")],
            },
        )
        self.catalogue = FakeCatalogue([make_model(BASE, name="Made up")])
        self.versions = FakeRegistry(samples=False)
        self.datasets = FakeDatasets()
        for contract, stand_in in (
            (Security, self.security),
            (Compute, self.compute),
            (Catalogue, self.catalogue),
            (Registry, self.versions),
            (Datasets, self.datasets),
        ):
            registry.current().provide(contract, stand_in)
        # The real one was made at the start, with the real catalogue. It is made again now.
        registry.current()._instances.pop(Llm, None)
        self.base = local_model(
            folder / "base",
            model__safetensors=weights("I am the base"),
            config__json=json.dumps(CONFIG).encode(),
        )
        self.catalogue.put_local_files(BASE, self.base.folder)

    @property
    def service(self) -> ServingService:
        found = registry.get(Serving)
        assert isinstance(found, ServingService)
        return found

    def file(self, name: str, content: bytes, role: FileRole) -> VersionFile:
        digest = artifacts.put(io.BytesIO(content), "adapter")
        return VersionFile(name=name, digest=digest, size_bytes=len(content), role=role)

    def version(self, says: str = "I am tuned", *, merged: bool = False) -> Version:
        if merged:
            files: tuple[VersionFile, ...] = (
                self.file("model.safetensors", weights(says), FileRole.WEIGHTS),
                self.file("config.json", json.dumps(CONFIG).encode(), FileRole.CONFIG),
            )
        else:
            files = (
                self.file("adapter_model.safetensors", weights(says), FileRole.ADAPTER),
                self.file(
                    "adapter_config.json", json.dumps(LORA).encode(), FileRole.ADAPTER_CONFIG
                ),
            )
        return self.register(says, files)

    def register(self, says: str, files: tuple[VersionFile, ...]) -> Version:
        base = BaseModel(
            model_id=BASE,
            name="Made up",
            revision="0" * 40,
            digest=self.catalogue.local_files(BASE).weights_digest,
        )
        new = replace(
            sample_new_version(says), files=files, base=base, line_id=sample.SAMPLE_LINE_ID
        )
        version = self.versions.register(new)
        self.catalogue.models[version.id] = make_model(version.id, base_model_id=BASE)
        return version

    def make_room(self, servers: int) -> None:
        assert isinstance(self.compute, SmallComputer)
        self.compute.room = servers

    # --- what a person does ---

    def call(self, method: str, path: str, status: int = 200, **more: Any) -> Any:
        answer = self.http.request(method, f"{API}{path}", **more)
        assert answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    def open(self, version: Version) -> str:
        chat: str = self.call("POST", "/chats", 201, json={"version_id": version.id})["id"]
        return chat

    def look(self, chat: str) -> Any:
        return self.call("GET", f"/chats/{chat}")

    def ask(self, chat: str, question: str, **settings: Any) -> None:
        body = {"question": question, **settings}
        self.call("POST", f"/chats/{chat}/questions", 202, json=body)

    def answers(self, chat: str, question: str, **settings: Any) -> Any:
        self.ask(chat, question, **settings)
        eventually(lambda: not self.look(chat)["is_writing"], 30)
        return self.look(chat)["turns"][-1]

    def running(self) -> int:
        return sum(p.used_by == SERVER and p.is_running() for p in self.compute.programs.values())

    def started(self) -> int:
        return sum(p.used_by == SERVER for p in self.compute.programs.values())


@pytest.fixture
def desk(client: TestClient, tmp_path: Path) -> Iterator[Desk]:
    yield from at_the_desk(client, tmp_path)


def at_the_desk(
    client: TestClient, folder: Path, compute: FakeCompute | None = None
) -> Iterator[Desk]:
    real = registry.get(Compute)
    made = Desk(client, folder, compute)
    yield made
    made.service.close()
    for program in made.compute.programs.values():
        program.end()
    registry.current().provide(Compute, real)  # So that it can stop with the app.


def test_both_models_answer_and_leave_the_memory_again(desk: Desk) -> None:
    chat = desk.open(desk.version())
    first = desk.look(chat)
    assert (first["tuned"]["name"], first["base"]["name"]) == ("v1", "Made up")
    turn = desk.answers(chat, "Hello")
    assert (turn["tuned"]["state"], turn["base"]["state"]) == ("complete", "complete"), turn
    assert turn["tuned"]["text"].split() == ["I", "am", "tuned"]
    assert turn["base"]["text"].split() == ["I", "am", "the", "base"]
    assert turn["tuned"]["first_word_ms"] is not None
    now = desk.look(chat)
    assert (now["tuned"]["state"], now["base"]["state"]) == ("ready", "ready")
    assert not now["one_by_one"]
    # One server for both, and nothing but the two endpoints of the chat.
    assert desk.running() == 1
    servers = desk.call("GET", "/servers")["items"]
    assert [(s["purpose"], s["is_test"]) for s in servers] == [("test_chat", True)] * 2

    started = time.monotonic()
    desk.call("DELETE", f"/chats/{chat}", 204)
    assert time.monotonic() - started < 10
    assert desk.running() == 0
    assert desk.call("GET", "/servers")["items"] == []
    desk.call("DELETE", f"/chats/{chat}", 204)  # Twice does nothing.
    gone = desk.call("GET", f"/chats/{chat}", 404)
    assert gone["code"] == "serving.chat_not_found"
    actions = desk.security.audit.actions()
    assert (actions.count("serving.model_started"), actions.count("serving.model_stopped")) == (
        2,
        2,
    )


def test_each_model_sees_its_own_earlier_answers(desk: Desk) -> None:
    llm = FakeLlm(desk.catalogue, answer=lambda r: "tuned" if r.version_id else "base")
    registry.current().provide(Llm, llm)
    chat = desk.open(desk.version())
    desk.answers(chat, "One")
    desk.answers(chat, "Two", instruction=" Be short. ", longest_answer=7, temperature=0.5)
    asked = {call.request.version_id: call.request for call in llm.calls[-2:]}
    assert len(asked) == 2
    for version, request in asked.items():
        said = "tuned" if version else "base"
        assert [(m.role, m.content) for m in request.messages] == [
            ("system", "Be short."),
            ("user", "One"),
            ("assistant", said),
            ("user", "Two"),
        ]
        assert (request.max_output_tokens, request.temperature) == (7, 0.5)
        assert request.model_id == BASE
        assert request.local_only
        assert not request.use_cache
        assert request.context.line_id == sample.SAMPLE_LINE_ID


def test_a_question_goes_through_the_licence_gate_and_the_ledger(desk: Desk) -> None:
    desk.answers(desk.open(desk.version()), "Hello")
    asked = [(c.model_id, c.purpose) for c in desk.catalogue.checks if c.purpose is Purpose.BASE]
    assert (BASE, Purpose.BASE) in asked
    report = desk.http.get("/api/v1/cost/entries").json()
    assert len(report["items"]) == 2, report


def test_an_answer_without_an_end_can_be_stopped(desk: Desk) -> None:
    chat = desk.open(desk.version())
    desk.ask(chat, "on and on", longest_answer=900)

    def texts() -> str:
        turn = desk.look(chat)["turns"][0]
        return str(turn["tuned"]["text"] + turn["base"]["text"])

    # They share a server, which answers for one adapter after the other. Either can be first.
    eventually(lambda: "am" in texts(), 20)
    refused = desk.call("POST", f"/chats/{chat}/questions", 409, json={"question": "More"})
    assert refused["code"] == "serving.chat_busy"
    desk.call("POST", f"/chats/{chat}/stop")
    eventually(lambda: not desk.look(chat)["is_writing"])
    turn = desk.look(chat)["turns"][0]
    assert {turn["tuned"]["state"], turn["base"]["state"]} == {"stopped"}
    assert turn["tuned"]["text"] or turn["base"]["text"]


def test_the_length_limit_ends_an_answer(desk: Desk) -> None:
    turn = desk.answers(desk.open(desk.version()), "Hello", longest_answer=2)
    assert (turn["tuned"]["state"], turn["tuned"]["text"].split()) == ("cut", ["I", "am"])
    assert "limit" in turn["tuned"]["reason"]


def test_closing_in_the_middle_of_an_answer_frees_the_memory(desk: Desk) -> None:
    chat = desk.open(desk.version())
    desk.ask(chat, "on and on")
    eventually(lambda: any(desk.look(chat)["turns"][0][side]["text"] for side in SIDES), 20)
    started = time.monotonic()
    desk.call("DELETE", f"/chats/{chat}", 204)
    assert time.monotonic() - started < 10
    assert desk.running() == 0


def test_two_models_that_do_not_fit_answer_one_after_the_other(desk: Desk) -> None:
    desk.make_room(1)
    chat = desk.open(desk.version(merged=True))
    now = desk.look(chat)
    assert (now["one_by_one"], now["base"]["state"]) == (True, "stopped")
    for n in range(2):
        turn = desk.answers(chat, f"Question {n}")
        assert turn["tuned"]["text"].split() == ["I", "am", "tuned"]
        assert turn["base"]["text"].split() == ["I", "am", "the", "base"]
        assert desk.running() == 1
    # The one that is loaded answers first, so each question needs only one change.
    assert desk.started() == 3
    desk.call("DELETE", f"/chats/{chat}", 204)
    assert desk.running() == 0


def test_merged_weights_that_fit_beside_the_base_answer_together(desk: Desk) -> None:
    chat = desk.open(desk.version(merged=True))
    turn = desk.answers(chat, "Hello")
    assert (turn["tuned"]["state"], turn["base"]["state"]) == ("complete", "complete"), turn
    assert not desk.look(chat)["one_by_one"]
    assert desk.running() == 2


def test_no_room_for_even_one_opens_no_chat(desk: Desk) -> None:
    desk.make_room(0)
    body = {"version_id": desk.version().id}
    answer = desk.call("POST", "/chats", 409, json=body)
    assert answer["code"] == "serving.not_enough_memory"
    assert desk.call("GET", "/servers")["items"] == []


def test_a_type_that_cannot_be_converted_says_so_and_offers_the_gpu_server(desk: Desk) -> None:
    tools = [sys.executable, "-c", "print('Model MadeUp is not supported!'); raise SystemExit(1)"]
    desk.compute.commands = {**desk.compute.commands, "python": tools}
    chat = desk.open(desk.version())
    eventually(lambda: desk.look(chat)["tuned"]["state"] == "failed")
    turn = desk.answers(chat, "Hello")
    for side in ("tuned", "base"):
        assert turn[side]["state"] == "failed"
        assert "does not know this type of model" in turn[side]["reason"]
        assert "GPU server" in turn[side]["next_step"]


def test_a_training_run_brings_a_warning(desk: Desk) -> None:
    chat = desk.open(desk.version())
    assert not desk.look(chat)["is_training"]
    desk.compute.runs["r"] = ComputeRun(
        id="r", target_id="local", state=RunState.RUNNING, created_at=utc_now()
    )
    assert desk.look(chat)["is_training"]


def test_a_model_that_was_stopped_comes_back_with_the_next_question(desk: Desk) -> None:
    chat = desk.open(desk.version())
    desk.answers(chat, "Hello")
    for server in desk.call("GET", "/servers")["items"]:
        desk.call("POST", f"/servers/{server['id']}/stop")
    assert desk.look(chat)["tuned"]["state"] == "stopped"
    assert desk.answers(chat, "Again")["tuned"]["state"] == "complete"


def test_two_chats_share_the_base_model(desk: Desk) -> None:
    one, two = desk.open(desk.version("I am one")), desk.open(desk.version("I am two"))
    desk.answers(one, "Hello")
    desk.call("DELETE", f"/chats/{one}", 204)
    turn = desk.answers(two, "Hello")
    assert turn["tuned"]["text"].split() == ["I", "am", "two"]
    assert turn["base"]["state"] == "complete"
    desk.call("DELETE", f"/chats/{two}", 204)
    assert desk.running() == 0


def test_a_window_that_vanished_frees_the_memory_too(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desk.service.chats, "_away", 1.0)
    chat = desk.open(desk.version())
    eventually(lambda: desk.running() == 1)
    for _ in range(6):  # Whoever looks keeps it open.
        time.sleep(0.3)
        desk.look(chat)
    eventually(lambda: desk.running() == 0 and not desk.call("GET", "/servers")["items"], 15)
    desk.call("GET", f"/chats/{chat}", 404)


def test_an_unknown_version_and_an_unknown_chat(desk: Desk) -> None:
    answer = desk.call("POST", "/chats", 404, json={"version_id": "nowhere"})
    assert answer["code"] == "serving.model_not_found"
    unknown = "01900000-0000-7000-8000-000000000001"
    desk.call("POST", f"/chats/{unknown}/stop", 404)
    desk.call("DELETE", f"/chats/{unknown}", 204)


# --- save as a training example ---


def save(desk: Desk, chat: str, status: int = 204, **changes: Any) -> Any:
    body = {"dataset_version_id": sample.DRAFT_VERSION_ID, "answer": "Right.", **changes}
    return desk.call("POST", f"/chats/{chat}/turns/0/example", status, json=body)


@pytest.fixture
def asked(desk: Desk) -> str:
    chat = desk.open(desk.version())
    desk.answers(chat, "Hello", instruction="Be short.")
    return chat


def last_row(desk: Desk) -> Any:
    return desk.datasets.rows[sample.DRAFT_VERSION_ID][-1]


def test_an_own_answer_becomes_a_row_of_a_person(desk: Desk, asked: str) -> None:
    save(desk, asked)
    row = last_row(desk)
    assert [(m.role, m.content) for m in row.messages] == [
        ("system", "Be short."),
        ("user", "Hello"),
        ("assistant", "Right."),
    ]
    assert (row.origin, row.teacher) == (RowOrigin.PERSON, None)
    assert row.written_by == "Local user"
    assert "serving.example_saved" in desk.security.audit.actions()


def test_an_answer_of_a_model_keeps_where_it_came_from(desk: Desk, asked: str) -> None:
    said = desk.look(asked)["turns"][0]["tuned"]["text"]
    save(desk, asked, answer=said, source="tuned")
    row = last_row(desk)
    assert row.origin is RowOrigin.TEACHER
    assert row.teacher.model_id == BASE
    assert row.written_by is None
    save(desk, asked, answer="Corrected.", source="tuned")
    row = last_row(desk)
    assert (row.origin, row.written_by) == (RowOrigin.TEACHER, "Local user")


def test_the_licence_can_forbid_to_learn_from_a_model(desk: Desk, asked: str) -> None:
    desk.catalogue.block(BASE)
    said = desk.look(asked)["turns"][0]["base"]["text"]
    answer = save(desk, asked, 403, answer=said, source="base")
    assert answer["code"] == "serving.licence_refused"
    assert "yourself" in answer["next_step"]
    save(desk, asked)


def test_what_cannot_be_saved(desk: Desk, asked: str) -> None:
    other = desk.datasets.create_draft(project_id="another", name="Another project")
    assert "another project" in save(desk, asked, 422, dataset_version_id=other.id)["detail"]
    save(desk, asked, 422, answer="   ")
    body = {"dataset_version_id": sample.DRAFT_VERSION_ID, "answer": "Right."}
    desk.call("POST", f"/chats/{asked}/turns/1/example", 422, json=body)
    save(desk, asked, 409, dataset_version_id=sample.CHAT_VERSION_ID)  # It is frozen.


# --- save as a test case ---


@pytest.fixture
def with_test_sets(settings: Settings) -> Iterator[TestClient]:
    """The app with the real datasets and test sets."""
    names = frozenset({"serving", "datasets", "evaluation"})
    headers = {"Authorization": f"Bearer {settings.token}"}
    app = create_app(replace(settings, enable_modules=names))
    with TestClient(app, BASE_URL, headers=headers) as opened:
        yield opened


def test_a_saved_case_that_is_also_training_data_is_found(
    with_test_sets: TestClient, tmp_path: Path
) -> None:
    real = registry.get(Compute), registry.get(Datasets)
    desk = Desk(with_test_sets, tmp_path)
    registry.current().provide(Datasets, real[1])
    try:
        version = desk.version()
        chat = desk.open(version)
        question = "Does the policy pay for a broken window after a storm in winter?"
        desk.answers(chat, question)
        draft = with_test_sets.post(
            "/api/v1/datasets/versions",
            json={"project_id": version.project_id, "line_id": version.line_id, "name": "Chat"},
        ).json()
        save(desk, chat, dataset_version_id=draft["id"], answer="Yes, up to 500 euros.")
        made = with_test_sets.post(
            "/api/v1/evaluation/test-sets",
            json={
                "line_id": version.line_id,
                "name": "From the chat",
                "note": "Saved in a test chat",
                "cases": [{"question": "What is an excess?", "reference": "Your own share."}],
            },
        )
        assert made.status_code == 201, made.text
        path = f"/api/v1/evaluation/test-sets/{made.json()['id']}"
        assert with_test_sets.get(path).json()["overlapping_cases"] == 0
        # The dialog can also add the case to a test set that is there already.
        case = {"question": question, "reference": "Yes, up to 500 euros."}
        added = with_test_sets.post(
            f"{path}/versions", json={"base_version": 1, "reason": "From the chat", "add": [case]}
        )
        assert added.status_code == 201, added.text
        assert with_test_sets.get(path).json()["overlapping_cases"] == 1
    finally:
        desk.service.close()
        registry.current().provide(Compute, real[0])


def test_the_chat_ends_with_the_files_of_its_version(desk: Desk) -> None:
    """The registry says so with an event."""
    version = desk.version()
    chat = desk.open(version)
    desk.answers(chat, "Hello")
    events.publish(
        TOPIC_FILES_DELETED,
        {"id": version.id, "digests": [file.digest for file in version.files]},
    )
    eventually(lambda: desk.look(chat)["tuned"]["state"] == "stopped", 20)
    assert desk.look(chat)["base"]["state"] == "ready"


def test_a_locked_key_ends_the_chats(desk: Desk) -> None:
    chat = desk.open(desk.version())
    desk.answers(chat, "Hello")
    for server in desk.call("GET", "/servers")["items"]:  # `security` does this.
        desk.call("POST", f"/servers/{server['id']}/stop")
    events.publish(SERVER_KEY, {"locked": True})
    eventually(lambda: desk.http.get(f"{API}/chats/{chat}").status_code == 404, 20)

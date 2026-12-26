"""The whole path of a test chat with the real llama.cpp and random mini models: verified
safetensors, own GGUF files, two answers side by side, and free memory at the end. See
`real_pack.py` for how to run it. It says nothing about the quality of any real model."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.registry import FileRole, VersionFile
from nx_engine.fakes.compute import workstation

from .real_pack import FOLDER, NEEDS_PACK, RealPack, make_models
from .support import eventually
from .test_chats import BASE, SIDES, Desk, at_the_desk

pytestmark = NEEDS_PACK

TRAINED = FOLDER.parent / "trained"
"""What `compute/tests/test_real_pack.py` trained on this computer: with MLX on a Mac, else with
PEFT."""
ROLES = {
    "adapter_model.safetensors": FileRole.ADAPTER,
    "adapters.safetensors": FileRole.ADAPTER,
    "adapter_config.json": FileRole.ADAPTER_CONFIG,
}


@pytest.fixture(scope="module")
def models(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_models(RealPack(), tmp_path_factory.mktemp("Modelle ä"))


@pytest.fixture
def desk(client: TestClient, tmp_path: Path, models: Path) -> Iterator[Desk]:
    pack = RealPack()
    pack.machine = replace(workstation(), gpus=())  # So that llama.cpp is chosen everywhere.
    for made in at_the_desk(client, tmp_path, pack):
        made.catalogue.put_local_files(BASE, models / "base")
        yield made


def adapter(desk: Desk, folder: Path) -> tuple[VersionFile, ...]:
    return tuple(
        desk.file(name, (folder / name).read_bytes(), role)
        for name, role in ROLES.items()
        if (folder / name).is_file()
    )


def answers(desk: Desk, chat: str, question: str, **settings: Any) -> Any:
    desk.ask(chat, question, **settings)
    eventually(lambda: not desk.look(chat)["is_writing"], 120)
    return desk.look(chat)["turns"][-1]


def test_a_new_adapter_answers_beside_its_base_and_leaves_the_memory(
    desk: Desk, models: Path
) -> None:
    chat = desk.open(desk.register("tuned", adapter(desk, models / "adapter")))
    first = answers(desk, chat, "Hello there", longest_answer=24)
    assert {first[side]["state"] for side in SIDES} <= {"complete", "cut"}, first
    assert first["tuned"]["text"] != first["base"]["text"]
    # The same question and settings give the same answer in a new chat.
    again = desk.open(next(iter(desk.versions.versions.values())))
    second = answers(desk, again, "Hello there", longest_answer=24)
    assert [first[side]["text"] for side in SIDES] == [second[side]["text"] for side in SIDES]
    assert desk.running() == 1  # The base model and its adapter share one server.
    desk.call("DELETE", f"/chats/{again}", 204)
    assert desk.running() == 1
    started = time.monotonic()
    desk.call("DELETE", f"/chats/{chat}", 204)
    print(f"The memory was free after {time.monotonic() - started:.1f} s")
    assert desk.running() == 0


@pytest.mark.skipif(not TRAINED.is_dir(), reason="nothing was trained on this computer")
def test_an_adapter_that_this_computer_trained_answers(desk: Desk) -> None:
    desk.catalogue.put_local_files(BASE, TRAINED / "base")
    chat = desk.open(desk.register("trained", adapter(desk, TRAINED / "adapter")))
    turn = answers(desk, chat, "Sample form 1: which colour?", longest_answer=24)
    print({side: turn[side]["text"] for side in SIDES})
    assert {turn[side]["state"] for side in SIDES} <= {"complete", "cut"}, turn
    assert turn["tuned"]["text"] != turn["base"]["text"]


def test_a_long_answer_can_be_stopped(desk: Desk, models: Path) -> None:
    chat = desk.open(desk.register("tuned", adapter(desk, models / "adapter")))
    desk.ask(chat, "Hello there", longest_answer=1000)
    eventually(lambda: any(desk.look(chat)["turns"][0][side]["text"] for side in SIDES), 60)
    started = time.monotonic()
    desk.call("POST", f"/chats/{chat}/stop")
    eventually(lambda: not desk.look(chat)["is_writing"])
    print(f"Both had stopped after {time.monotonic() - started:.1f} s")

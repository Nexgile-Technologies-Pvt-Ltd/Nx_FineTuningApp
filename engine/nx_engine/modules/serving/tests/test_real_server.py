"""The real llama.cpp server behind the real door, with random mini models. See
`real_pack.py` for how to run it. It says nothing about the quality of any real model."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.registry import FileRole, Version, VersionFile
from nx_engine.contracts.serving import Endpoint, ModelRef, Purpose
from nx_engine.core.db import Database
from nx_engine.fakes.registry import sample_new_version

from .real_pack import NEEDS_PACK, RealPack, make_models
from .support import BASE, World

pytestmark = NEEDS_PACK

TOLERANCE = {"16 bit": 0.01, "8 bit": 0.15}
"""How far the natural logarithm of a probability may differ between merged weights and
base plus adapter, for the ten most likely words (docs/decisions/E15.6.md)."""
QUESTION = "Hello there, what about claim 42?"
GB = 1024**3


@pytest.fixture(scope="module")
def models(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_models(RealPack(), tmp_path_factory.mktemp("Modelle ä"))


@pytest.fixture
def world(workspace: Database, tmp_path: Path, models: Path) -> Iterator[World]:
    made = World(workspace, tmp_path, compute=RealPack())
    made.catalogue.put_local_files(BASE, models / "base")
    yield made
    made.close()


def file(world: World, path: Path, role: FileRole) -> VersionFile:
    return world.file(path.name, path.read_bytes(), role)


def tuned(world: World, models: Path) -> Version:
    files = (
        file(world, models / "adapter" / "adapter_model.safetensors", FileRole.ADAPTER),
        file(world, models / "adapter" / "adapter_config.json", FileRole.ADAPTER_CONFIG),
    )
    return world.add("adapter", replace(sample_new_version("adapter"), files=files))


def merged(world: World, models: Path) -> Version:
    def role(name: str) -> FileRole:
        if name.endswith(".safetensors"):
            return FileRole.WEIGHTS
        return FileRole.TOKENIZER if "token" in name else FileRole.CONFIG

    files = tuple(file(world, p, role(p.name)) for p in sorted((models / "merged").iterdir()))
    return world.add("merged", replace(sample_new_version("merged"), files=files))


def ask(world: World, endpoint: Endpoint, **more: Any) -> dict[str, Any]:
    now = world.controller.get(endpoint.id)
    answer = world.http.post(
        f"{now.base_url}/chat/completions",
        json={
            "messages": [{"role": "user", "content": QUESTION}],
            "max_tokens": 24,
            "temperature": 0,
            "logprobs": True,
            "top_logprobs": 10,
            **more,
        },
        headers={"Authorization": f"Bearer {now.api_key}"},
    )
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()["choices"][0]
    return found


def chances(answer: dict[str, Any]) -> dict[str, float]:
    """The ten most likely first words, with the logarithm of their probability."""
    return {
        one["token"]: one["logprob"] for one in answer["logprobs"]["content"][0]["top_logprobs"]
    }


@pytest.mark.parametrize("precision", ["16 bit", "8 bit"])
def test_merged_weights_answer_like_base_plus_adapter(
    world: World, models: Path, precision: str
) -> None:
    world.set_memory(total=24 * GB, free=22 * GB, on_gpu=precision == "16 bit")
    refs = [
        ModelRef.base(BASE),
        ModelRef.version(tuned(world, models).id),
        ModelRef.version(merged(world, models).id),
    ]
    endpoints = [world.controller.start(ref, Purpose.EVALUATION) for ref in refs]
    ready = [world.ready(e) for e in endpoints]
    assert {e.precision for e in ready} == {precision}
    base, with_adapter, one_file = (ask(world, e) for e in ready)
    assert base["message"]["content"] != with_adapter["message"]["content"]
    first, second = chances(with_adapter), chances(one_file)
    shared = first.keys() & second.keys()
    furthest = max(abs(first[word] - second[word]) for word in shared)
    print(f"{precision}: {len(shared)} of 10 words, furthest apart {furthest:.4f}")
    assert len(shared) >= 8
    assert furthest <= TOLERANCE[precision]
    if precision == "16 bit":
        assert with_adapter["message"]["content"] == one_file["message"]["content"]


def test_the_admin_routes_are_closed_and_the_log_holds_no_question(
    world: World, models: Path
) -> None:
    endpoint = world.controller.start(ModelRef.version(tuned(world, models).id), Purpose.TEST_CHAT)
    endpoint = world.ready(endpoint)
    before = ask(world, endpoint)["message"]["content"]
    root = endpoint.base_url.removesuffix("/v1")
    headers = {"Authorization": f"Bearer {endpoint.api_key}"}
    off = [{"id": 0, "scale": 0.0}]
    for path in ("/lora-adapters", "/v1/lora-adapters", "/props", "/slots", "/v1/../lora-adapters"):
        for method in ("GET", "POST"):
            answer = world.http.request(method, root + path, headers=headers, json=off)
            assert answer.status_code == 404, (method, path)
    # The server itself asks for a key as well, and nobody outside the door has it.
    group = next(iter(world.controller._groups.values()))
    assert group.server is not None
    direct = group.server.upstream.base_url
    assert world.http.post(f"{direct}/lora-adapters", json=off, headers=headers).status_code == 401
    assert ask(world, endpoint)["message"]["content"] == before
    logs = b"".join(p.read_bytes() for p in (world.folder / "logs").glob("*.log"))
    assert b"claim 42" not in logs


def test_tokens_are_counted_and_words_arrive_one_by_one(world: World) -> None:
    endpoint = world.ready(world.controller.start(ModelRef.base(BASE), Purpose.EVALUATION))
    headers = {"Authorization": f"Bearer {endpoint.api_key}"}
    counted = world.http.post(
        f"{endpoint.base_url}/../tokenize", json={"content": QUESTION}, headers=headers
    )
    assert len(counted.json()["tokens"]) > 5
    body = {"messages": [{"role": "user", "content": QUESTION}], "max_tokens": 8, "stream": True}
    with world.http.stream(
        "POST", f"{endpoint.base_url}/chat/completions", json=body, headers=headers
    ) as answer:
        lines = [line for line in answer.iter_lines() if line.startswith("data: ")]
    assert lines[-1] == "data: [DONE]"
    assert json.loads(lines[0][6:])["choices"][0]["delta"]
    assert len(lines) > 5


def test_a_damaged_file_of_ours_is_made_again(world: World) -> None:
    endpoint = world.ready(world.controller.start(ModelRef.base(BASE), Purpose.EVALUATION))
    said = ask(world, endpoint)["message"]["content"]
    world.controller.stop(endpoint.id)
    made = next((world.folder / "served").glob("*.gguf"))
    made.write_bytes(made.read_bytes()[:5000])
    again = world.ready(world.controller.start(ModelRef.base(BASE), Purpose.EVALUATION))
    assert ask(world, again)["message"]["content"] == said

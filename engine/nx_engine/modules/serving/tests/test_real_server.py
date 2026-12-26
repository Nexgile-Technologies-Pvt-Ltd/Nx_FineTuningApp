"""The real llama.cpp server behind the real door, with random mini models. See
`real_pack.py` for how to run it. It says nothing about the quality of any real model."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import jinja2
import pytest
from nx_engine.contracts.registry import FileRole, Version, VersionFile
from nx_engine.contracts.serving import Endpoint, ModelRef, Purpose
from nx_engine.core.db import Database
from nx_engine.fakes.registry import sample_new_version
from tokenizers import Tokenizer

from .real_pack import NEEDS_PACK, PATIENCE, RealPack, make_models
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
    made.patience = PATIENCE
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
    # The model is random. A sign can take several of its words, and then they arrive together.
    body = {"messages": [{"role": "user", "content": QUESTION}], "max_tokens": 60, "stream": True}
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


FIRST = "{% for message in messages %}"
BEGIN = "{% if loop.first %}{{ '<s>' }}{% endif %}"


@pytest.mark.parametrize(
    "case", ["nothing is said", "a start that the template lacks", "a start", "an older one"]
)
def test_a_chat_has_the_same_tokens_as_in_training(
    world: World, models: Path, tmp_path: Path, case: str
) -> None:
    """Found by scenario 8 (#211). Training writes the chat with the template of the model, and
    turns it into tokens with `tokenizer.json`, without anything before or after it."""
    folder = tmp_path / "base"
    shutil.copytree(models / "base", folder)
    config = json.loads((folder / "tokenizer_config.json").read_text("utf-8"))
    template = folder / "chat_template.jinja"
    assert "add_bos_token" not in config and "add_prefix_space" not in config
    if case == "a start that the template lacks":
        config["add_bos_token"] = True
    if case == "a start":
        begins = template.read_text("utf-8").replace(FIRST, FIRST + BEGIN)
        template.write_text(begins, "utf-8", newline="\n")
    if case == "an older one":
        words = json.loads((folder / "tokenizer.json").read_text("utf-8"))
        prepend = {"type": "Prepend", "prepend": "\u2581"}
        words["normalizer"] = {"type": "Sequence", "normalizers": [prepend, words["normalizer"]]}
        (folder / "tokenizer.json").write_text(json.dumps(words))
    (folder / "tokenizer_config.json").write_text(json.dumps(config))
    world.catalogue.put_local_files(BASE, folder)
    endpoint = world.ready(world.controller.start(ModelRef.base(BASE), Purpose.EVALUATION))

    environment = jinja2.Environment()
    messages = [{"role": "user", "content": QUESTION}]
    text = environment.from_string(template.read_text("utf-8")).render(
        messages=messages, add_generation_prompt=True
    )
    known = Tokenizer.from_file(str(folder / "tokenizer.json"))
    wanted = known.encode(text, add_special_tokens=False).ids
    answer = world.http.post(
        f"{endpoint.base_url}/chat/completions",
        json={"messages": messages, "max_tokens": 1},
        headers={"Authorization": f"Bearer {endpoint.api_key}"},
    )
    assert answer.json()["usage"]["prompt_tokens"] == len(wanted)
    # The app checks one text by itself at each start, so there is something to compare.
    group = next(iter(world.controller._groups.values()))
    assert group.model and group.model.reads and len(group.model.reads.tokens) > 50

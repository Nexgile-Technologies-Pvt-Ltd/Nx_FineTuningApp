"""The real vLLM behind the real door, with random mini models.

    NX_VLLM_PYTHON=<python> uv run pytest <this file> -p no:xdist

`NX_VLLM_PYTHON` is a Python with vLLM 0.35.0. It can be the one of the pack on a computer
with an NVIDIA GPU, or one with vLLM's build for the processor. It says nothing about the
quality or the speed of any real model."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from nx_engine.contracts.registry import FileRole, Version
from nx_engine.contracts.serving import Engine, ModelRef, Purpose, StartFailedError
from nx_engine.core.db import Database
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.serving import health, vllm

from .support import BASE, HERE, World
from .test_real_server import QUESTION, ask, chances, file, merged, tuned

PYTHON = os.environ.get("NX_VLLM_PYTHON")
pytestmark = [
    pytest.mark.skipif(PYTHON is None, reason="set NX_VLLM_PYTHON"),
    pytest.mark.timeout(600),
]
TOLERANCE = 0.01
"""See `test_real_server.py`. This holds with 32-bit numbers, and proves that both ways
calculate the same. docs/decisions/E15.6.md says what rounding to 16 bits changes."""
WIDTH = "128"
"""vLLM on a processor needs attention heads of 32."""


@pytest.fixture(scope="module")
def models(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("Modelle ä")
    script = str(HERE / "make_mini_models.py")
    subprocess.run([str(PYTHON), "-I", script, str(folder), WIDTH], check=True)
    return folder


@pytest.fixture(scope="module")
def on_a_gpu() -> bool:
    asked = "import torch, sys; sys.exit(not torch.cuda.is_available())"
    return subprocess.run([str(PYTHON), "-I", "-c", asked], check=False).returncode == 0


@pytest.fixture
def world(
    workspace: Database,
    tmp_path: Path,
    models: Path,
    on_a_gpu: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[World]:
    compute = FakeCompute(commands={"python": [str(PYTHON)]})
    arguments = vllm.arguments
    monkeypatch.setattr(
        vllm, "arguments", lambda *given: [*arguments(*given), "--dtype", "float32"]
    )
    if not on_a_gpu:
        monkeypatch.setenv("VLLM_CPU_KVCACHE_SPACE", "1")
    made = World(workspace, tmp_path, compute=compute, engine=Engine.VLLM)
    made.patience = timedelta(minutes=5)
    made.catalogue.put_local_files(BASE, models / "base")
    yield made
    made.close()


def broken(world: World, models: Path) -> Version:
    """An adapter for a model of another size."""
    weights = models.parent / "broken.safetensors"
    code = (
        "import sys, torch; from safetensors.torch import load_file, save_file;"
        "save_file({k: torch.cat([v, v], -1) if 'lora_A' in k else v"
        " for k, v in load_file(sys.argv[1]).items()}, sys.argv[2])"
    )
    source = models / "adapter" / "adapter_model.safetensors"
    subprocess.run([str(PYTHON), "-I", "-c", code, str(source), str(weights)], check=True)
    files = (
        replace(file(world, weights, FileRole.ADAPTER), name="adapter_model.safetensors"),
        file(world, models / "adapter" / "adapter_config.json", FileRole.ADAPTER_CONFIG),
    )
    return world.add("broken", replace(sample_new_version("broken"), files=files))


def test_the_whole_path(world: World, models: Path) -> None:
    """One test, because each start of vLLM takes a while."""
    first = tuned(world, models)
    world.registry.allow(first.id)
    live = world.ready(world.controller.start(ModelRef.version(first.id), Purpose.PRODUCTION))
    base = world.ready(world.controller.start(ModelRef.base(BASE), Purpose.EVALUATION))
    assert ask(world, base)["message"]["content"] != ask(world, live)["message"]["content"]

    speed = health.measure(
        lambda: httpx.Client(trust_env=False), world.controller.for_own_question(live)
    )
    print(f"{speed} tokens per second")
    assert speed

    # An adapter that does not fit is refused, and the server goes on.
    bad = world.controller.start(ModelRef.version(broken(world, models).id), Purpose.TEST_CHAT)
    with pytest.raises(StartFailedError, match="cannot put this adapter"):
        world.ready(bad)
    assert world.controller.get(live.id).restarts == 0
    assert world.started() == 1

    # Nobody else can load one, and the admin routes are closed.
    group = next(iter(world.controller._groups.values()))
    assert group.server is not None
    direct, key = group.server.upstream.base_url, group.server.upstream.key
    body = {"lora_name": "mine", "lora_path": str(models / "adapter")}
    for headers in ({}, {"Authorization": f"Bearer {live.api_key}"}):
        answer = world.http.post(f"{direct}/v1/load_lora_adapter", json=body, headers=headers)
        assert answer.status_code == 401
    for path in ("/pause", "/update_weights", "/invocations", "/abort_requests", "/metrics"):
        answer = world.http.post(direct + path, json={}, headers={"Authorization": f"Bearer {key}"})
        assert answer.status_code == 404, path

    # A question that comes through the API of a cluster has the key in another header.
    known = world.http.get(f"{direct}/v1/models", headers={"X-Nx-Key": key}).json()["data"]
    question = {
        "model": known[0]["id"],
        "messages": [{"role": "user", "content": QUESTION}],
        "max_tokens": 2,
    }
    for other, status in ((key, 200), ("wrong", 401)):
        answer = world.http.post(
            f"{direct}/v1/chat/completions",  # llm: asks the server itself
            json=question,
            headers={"X-Nx-Key": other},
        )
        assert answer.status_code == status, answer.text

    # Tokens are counted as with llama.cpp.
    headers = {"Authorization": f"Bearer {base.api_key}"}
    counted = world.http.post(
        f"{base.base_url}/../tokenize", json={"content": QUESTION}, headers=headers
    )
    assert len(counted.json()["tokens"]) > 5

    # The same model, once merged and once as base plus adapter.
    one_file = world.ready(
        world.controller.start(ModelRef.version(merged(world, models).id), Purpose.EVALUATION)
    )
    by_number = {"return_tokens_as_token_ids": True}  # Half a letter has no name of its own.
    with_adapter, as_one = (ask(world, e, **by_number) for e in (live, one_file))
    first_words, second_words = chances(with_adapter), chances(as_one)
    shared = first_words.keys() & second_words.keys()
    furthest = max(abs(first_words[word] - second_words[word]) for word in shared)
    print(f"{len(shared)} of 10 words, furthest apart {furthest:.4f}")
    assert len(shared) >= 8
    assert furthest <= TOLERANCE
    assert with_adapter["message"] == as_one["message"]

    logs = b"".join(p.read_bytes() for p in (world.folder / "logs").glob("*.log"))
    assert b"claim 42" not in logs

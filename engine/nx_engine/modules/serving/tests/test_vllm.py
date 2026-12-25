"""vLLM behind the same controller. The program is a stand-in, and the guard for its routes is
the real one. `test_real_vllm.py` has the tests with the real server."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from nx_engine.contracts.compute import GpuVendor, PackKind
from nx_engine.contracts.serving import (
    EndpointState,
    Engine,
    ModelRef,
    NotSupportedError,
    NotTrustedError,
    Purpose,
    ServingError,
    StartFailedError,
)
from nx_engine.core.db import Database
from nx_engine.fakes.compute import FakeCompute, workstation
from nx_engine.modules.serving import sizes, vllm
from nx_engine.modules.serving.conversion import Precision
from nx_engine.modules.serving.engines import Load, LoadedAdapter, LoadedModel
from nx_engine.modules.serving.service import fits_vllm
from nx_engine.modules.serving.tools import serve_vllm

from .support import BASE, LORA, World, eventually

CHAT, LIVE = Purpose.TEST_CHAT, Purpose.PRODUCTION
GB = 1024**3


@pytest.fixture
def world(workspace: Database, tmp_path: Path) -> Iterator[World]:
    made = World(workspace, tmp_path, engine=Engine.VLLM)
    yield made
    made.close()


def version(world: World, says: str, config: Any = LORA) -> ModelRef:
    return ModelRef.version(world.adapter(says, config).id)


def test_a_new_adapter_needs_no_new_server(world: World) -> None:
    first = world.ready(world.controller.start(version(world, "I am the first"), CHAT))
    second = world.ready(world.controller.start(version(world, "I am the second"), CHAT))
    base = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    assert [world.said(e) for e in (first, second, base)] == [
        "I am the first",
        "I am the second",
        "the base",
    ]
    assert world.started() == 1
    assert (first.engine, first.precision) == (Engine.VLLM, "16 bit")


def test_a_server_without_room_for_adapters_is_replaced(world: World) -> None:
    """Not every model can have adapters, so a base model starts without room for them."""
    base = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    tuned = world.ready(world.controller.start(version(world, "I am the first"), CHAT))
    assert (world.said(base), world.said(tuned)) == ("the base", "I am the first")
    assert world.started() == 2


def test_an_adapter_that_is_larger_than_the_others(world: World) -> None:
    small = world.ready(world.controller.start(version(world, "small"), CHAT))
    large = {**LORA, "r": 100}
    big = world.ready(world.controller.start(version(world, "large", large), CHAT))
    assert (world.said(small), world.said(big)) == ("small", "large")
    assert world.started() == 2
    with pytest.raises(StartFailedError, match="rank 600"):
        world.ready(world.controller.start(version(world, "x", {**LORA, "r": 600}), CHAT))


def test_an_adapter_that_vllm_refuses_changes_nothing_for_the_others(world: World) -> None:
    good = world.adapter("I am the first")
    world.registry.allow(good.id)
    live = world.ready(world.controller.start(ModelRef.version(good.id), LIVE))
    bad = world.controller.start(version(world, "does not fit"), CHAT)
    with pytest.raises(StartFailedError, match="cannot put this adapter"):
        world.ready(bad)
    assert world.said(live) == "I am the first"
    assert (world.started(), world.controller.get(live.id).restarts) == (1, 0)


def test_an_adapter_that_ends_the_server(world: World) -> None:
    """The one that ran before comes back without it."""
    first = world.ready(world.controller.start(version(world, "I am the first"), CHAT))
    bad = world.controller.start(version(world, "breaks the server"), CHAT)
    with pytest.raises(StartFailedError, match="stopped answering"):
        world.ready(bad)
    assert world.said(first) == "I am the first"
    assert world.controller.get(bad.id).state is EndpointState.FAILED


def test_no_second_server_beside_one_for_real_users_without_memory(world: World) -> None:
    good = world.adapter("I am the first")
    world.registry.allow(good.id)
    world.set_memory(total=24 * GB, free=22 * GB, on_gpu=True)
    live = world.ready(world.controller.start(ModelRef.version(good.id), LIVE))
    world.set_memory(total=24 * GB, free=100_000, on_gpu=True)
    assert world.said(world.ready(world.controller.start(version(world, "small"), CHAT)))
    large = world.controller.start(version(world, "large", {**LORA, "r": 100}), CHAT)
    with pytest.raises(StartFailedError, match="keeps running"):
        world.ready(large)
    assert world.said(live) == "I am the first"
    assert world.started() == 1


def test_merged_weights_leave_no_copy_behind(world: World) -> None:
    merged = world.ready(
        world.controller.start(ModelRef.version(world.merged("I am merged").id), CHAT)
    )
    base = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    assert (world.said(merged), world.said(base)) == ("I am merged", "the base")
    folder = world.folder / "vllm"
    assert len(list(folder.glob("model-*"))) == 2
    world.controller.stop(merged.id)
    world.controller.stop(base.id)
    # The files of the base are links to the ones in the catalogue. They need no space.
    eventually(lambda: len(list(folder.glob("model-*"))) == 1)
    (left,) = folder.glob("model-*")
    assert (left / "model.safetensors").stat().st_nlink > 1


def test_nothing_is_left_of_weights_that_were_deleted(world: World) -> None:
    one, two = world.adapter("I am one"), world.adapter("I am two")
    merged = world.merged("I am merged")
    for made in (one, two, merged):
        endpoint = world.ready(world.controller.start(ModelRef.version(made.id), CHAT))
        assert endpoint.id
    folder = world.folder / "vllm"
    assert (len(list(folder.glob("adapter-*"))), len(list(folder.glob("model-*")))) == (2, 2)
    world.vllm.forget({file.digest for file in (*one.files, *merged.files)})
    assert (len(list(folder.glob("adapter-*"))), len(list(folder.glob("model-*")))) == (1, 1)
    world.vllm.forget()
    assert (len(list(folder.glob("adapter-*"))), len(list(folder.glob("model-*")))) == (0, 1)


def test_a_changed_file_is_not_loaded(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    local = world.catalogue.local_files(BASE)
    monkeypatch.setattr(world.catalogue, "local_files", lambda model_id: local)
    first = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    world.controller.stop(first.id)
    file = world.folder / "base" / "model.safetensors"
    file.write_bytes(file.read_bytes() + b" and more")
    with pytest.raises(StartFailedError, match="missing or was changed"):
        world.ready(world.controller.start(ModelRef.base(BASE), CHAT))


def test_an_adapter_is_written_for_each_server_and_goes_with_it(world: World) -> None:
    """Weights of the user are readable only while a server needs them (DSK-12)."""
    ref = version(world, "first")
    first = world.ready(world.controller.start(ref, CHAT))
    (file,) = (world.folder / "vllm").glob("adapter-*/files/adapter_model.safetensors")
    right, state = file.read_bytes(), file.stat()
    world.controller.stop(first.id)
    eventually(lambda: not list((world.folder / "vllm").glob("adapter-*")))
    # A file that somebody else put there is not used, whatever its date is.
    file.parent.mkdir(parents=True)
    file.write_bytes(right[:-1] + b"?")
    os.utime(file, ns=(state.st_atime_ns, state.st_mtime_ns))
    world.ready(world.controller.start(ref, CHAT))
    assert file.read_bytes() == right


# --- what vLLM is told ---

MODEL = LoadedModel(Path("/models/one"), 10)


def load(*adapters: LoadedAdapter) -> Load:
    return Load(
        model=MODEL, adapters=adapters, context_tokens=4096, slots=2, cache_bytes=7, on_gpu=True
    )


def test_the_arguments() -> None:
    plain = vllm.arguments(load(), 5000, None)
    assert "--enable-lora" not in plain
    assert "--trust-remote-code" not in plain
    assert plain[plain.index("--load-format") + 1] == "safetensors"
    assert plain[plain.index("--host") + 1] == "127.0.0.1"
    one = vllm.arguments(load(LoadedAdapter("abc", Path("/a/b"), 1, 16)), 5000, 32)
    assert one[one.index("--lora-modules") + 1] == f"abc={Path('/a/b')}"
    assert one[one.index("--max-lora-rank") + 1] == "32"


def test_a_request_names_its_adapter() -> None:
    assert vllm.prepare({"messages": [], "model": "x"}, "abc") == {"messages": [], "model": "abc"}
    assert vllm.prepare({"messages": []}, None)["model"] == "base"
    assert vllm.prepare({"content": "Hello"}, None) == {
        "prompt": "Hello",
        "add_special_tokens": False,
        "model": "base",
    }


@pytest.mark.parametrize(
    ("log", "kind", "says"),
    [
        (b"torch.OutOfMemoryError: CUDA out of memory. Tried", StartFailedError, "memory"),
        (b"ValueError: No available memory for the cache blocks. Try", StartFailedError, "memory"),
        (b"The NVIDIA driver on your system is too old (found", StartFailedError, "the GPU"),
        (b"set the option `trust_remote_code=True` to remove", NotTrustedError, "own code"),
        (
            b"Model architectures ['Made'] are not supported for now. Supported",
            NotSupportedError,
            "this type",
        ),
        (b"MadeForCausalLM does not support LoRA yet.", NotSupportedError, "adapter"),
        (b"something else /home/secret", StartFailedError, "code 1"),
    ],
)
def test_reasons(log: bytes, kind: type[ServingError], says: str) -> None:
    error = vllm.explain(1, log)
    assert type(error) is kind
    assert says in error.detail
    assert "secret" not in error.detail


def test_where_vllm_is_used() -> None:
    compute = FakeCompute()
    gpu = workstation().gpus[0]
    shape = sizes.Shape(parameters=1000, cache_values=10, longest=1000)
    plan = sizes.choose(shape, workstation(), gpu)
    assert fits_vllm(compute, plan, gpu)
    assert not fits_vllm(compute, plan, replace(gpu, vendor=GpuVendor.AMD))
    assert not fits_vllm(compute, replace(plan, precision=Precision.Q8), gpu)
    assert not fits_vllm(compute, replace(plan, on_gpu=False), gpu)
    del compute.installed[PackKind.GPU_SERVER]
    assert not fits_vllm(compute, plan, gpu)


# --- the guard before the routes of vLLM ---


def call(method: str, path: str, key: str | None, header: str = "Authorization") -> int:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        if key == "secret":  # vLLM looks for its key too, in the usual place.
            assert dict(scope["headers"])[b"authorization"] == b"Bearer secret"
        await send({"type": "http.response.start", "status": 299, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def ask() -> int:
        transport = httpx.ASGITransport(serve_vllm.Closed(app))
        async with httpx.AsyncClient(transport=transport, base_url="http://here") as http:
            text = f"Bearer {key}" if header == "Authorization" else str(key)
            headers = {header: text} if key else {}
            answer = await http.request(method, path, headers=headers)
            if answer.status_code != 299:
                assert json.loads(answer.content)["error"]["type"] == "permission_error"
            return answer.status_code

    return asyncio.run(ask())


@pytest.mark.parametrize(
    ("method", "path", "without", "wrong", "right"),
    [
        ("GET", "/health", 299, 299, 299),
        ("GET", "/v1/models", 401, 401, 299),
        ("POST", "/v1/chat/completions", 401, 401, 299),
        ("POST", "/v1/load_lora_adapter", 401, 401, 299),
        ("GET", "/v1/load_lora_adapter", 404, 404, 404),
        # vLLM leaves these open without a key.
        ("POST", "/pause", 404, 404, 404),
        ("POST", "/update_weights", 404, 404, 404),
        ("POST", "/invocations", 404, 404, 404),
        ("GET", "/metrics", 404, 404, 404),
        ("GET", "/v1/../pause", 404, 404, 404),
    ],
)
def test_only_the_controller_reaches_a_few_routes(
    monkeypatch: pytest.MonkeyPatch, method: str, path: str, without: int, wrong: int, right: int
) -> None:
    monkeypatch.setenv(serve_vllm.KEY, "secret")
    for header in ("Authorization", "X-Nx-Key"):  # The second one is for a cluster.
        found = [call(method, path, key, header) for key in (None, "other", "secret")]
        assert found == [without, wrong, right]


def test_nobody_outside_can_load_an_adapter(world: World) -> None:
    """Not through the door, and not at the server itself without its key."""
    endpoint = world.ready(world.controller.start(version(world, "I am the first"), CHAT))
    root = endpoint.base_url.removesuffix("/v1")
    headers = {"Authorization": f"Bearer {endpoint.api_key}"}
    body = {"lora_name": "mine", "lora_path": "/tmp/mine"}
    for path in ("/v1/load_lora_adapter", "/v1/unload_lora_adapter", "/v1/../v1/load_lora_adapter"):
        assert world.http.post(root + path, json=body, headers=headers).status_code == 404
    group = next(iter(world.controller._groups.values()))
    assert group.server is not None
    direct = f"{group.server.upstream.base_url}/v1/load_lora_adapter"
    assert world.http.post(direct, json=body, headers=headers).status_code == 401


def test_counting_tokens(world: World) -> None:
    endpoint = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    answer = world.http.post(
        f"{endpoint.base_url}/../tokenize",
        json={"content": "Hello there"},
        headers={"Authorization": f"Bearer {endpoint.api_key}"},
    )
    assert answer.json()["tokens"] == ["Hello", "there"]

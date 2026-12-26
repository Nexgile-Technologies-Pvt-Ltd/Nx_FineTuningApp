"""Starting, sharing, replacing and ending model servers. The programs are stand-ins, the
processes and connections are real."""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from functools import partial
from pathlib import Path

import pytest
from nx_engine.contracts.registry import SignatureInvalidError, SignatureMissingError
from nx_engine.contracts.serving import (
    EndpointNotFoundError,
    EndpointState,
    LicenceRefusedError,
    ModelNotFoundError,
    ModelRef,
    NotEnoughMemoryError,
    NotReleasedError,
    NotTrustedError,
    Purpose,
    StartFailedError,
)
from nx_engine.core.db import Database
from nx_engine.fakes.registry import sample_base
from nx_engine.modules.serving import controller as module
from nx_engine.modules.serving import conversion, engines
from nx_engine.modules.serving.engines import RunningServer
from nx_engine.modules.serving.llama_cpp import free_port

from .support import BASE, LORA, MB, World, eventually

CHAT, TEST, LIVE = Purpose.TEST_CHAT, Purpose.EVALUATION, Purpose.PRODUCTION
GB = 1024 * MB


@pytest.fixture
def world(workspace: Database, tmp_path: Path) -> Iterator[World]:
    made = World(workspace, tmp_path)
    yield made
    made.close()


def test_a_base_model_and_two_versions_share_one_server(world: World) -> None:
    refs = [
        ModelRef.base(BASE),
        ModelRef.version(world.adapter("I am the first").id),
        ModelRef.version(world.adapter("I am the second").id),
    ]
    endpoints = [world.controller.start(ref, TEST) for ref in refs]
    assert {e.state for e in endpoints} == {EndpointState.STARTING}
    ready = [world.ready(e) for e in endpoints]
    assert [world.said(e) for e in ready] == ["the base", "I am the first", "I am the second"]
    assert len({e.base_url for e in ready}) == len({e.api_key for e in ready}) == 3
    eventually(lambda: len(world.servers()) == 1)
    assert {(e.precision, e.is_test) for e in ready} == {("16 bit", True)}


def test_merged_weights_have_a_server_of_their_own(world: World) -> None:
    base = world.ready(world.controller.start(ModelRef.base(BASE), TEST))
    merged = world.controller.start(ModelRef.version(world.merged("I am merged").id), TEST)
    assert world.said(world.ready(merged)) == "I am merged"
    assert world.said(base) == "the base"
    assert len(world.servers()) == 2
    names = [p.name for p in (world.folder / "served").iterdir()]
    assert not [n for n in names if n.startswith("work-")]


def test_starting_twice_gives_the_same_endpoint(world: World) -> None:
    ref = ModelRef.base(BASE)
    first = world.controller.start(ref, TEST)
    assert world.controller.start(ref, TEST).id == first.id
    assert world.controller.start(ref, CHAT).id != first.id
    world.ready(first)
    assert world.started() == 1


# --- what must not be loaded ---


@pytest.mark.parametrize("error", [SignatureInvalidError, SignatureMissingError])
def test_an_adapter_without_a_valid_signature_is_not_loaded(
    world: World, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    version = world.adapter("I am not signed")

    def refuse(*args: object, **more: object) -> None:
        raise error("The signature of v1 is not valid.")

    monkeypatch.setattr(world.registry, "check_load", refuse)
    with pytest.raises(NotTrustedError, match="signature") as caught:
        world.controller.start(ModelRef.version(version.id), CHAT)
    assert "Do not load" in caught.value.next_step or "sign it" in caught.value.next_step
    assert world.compute.programs == {}
    assert world.controller.endpoints() == []


def test_an_adapter_of_another_base_model_is_refused(world: World) -> None:
    other = world.adapter("I belong elsewhere", base=replace(sample_base(), model_id=BASE))
    with pytest.raises(NotTrustedError, match="trained on"):
        world.controller.start(ModelRef.version(other.id), CHAT)
    # The same name, but somebody changed the weights of the base model.
    version = world.adapter("I am the first")
    world.add_base("another base")
    with pytest.raises(NotTrustedError, match="another one"):
        world.controller.start(ModelRef.version(version.id), CHAT)
    assert world.compute.programs == {}


def test_a_file_that_was_changed_after_the_check_is_not_loaded(world: World) -> None:
    version = world.adapter("I am the first")
    digest = next(f.digest for f in version.files if f.name == "adapter_model.safetensors")
    world.files[digest] = world.files[digest].replace(b"first", b"worst")
    base = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    endpoint = world.controller.start(ModelRef.version(version.id), CHAT)
    with pytest.raises(StartFailedError, match="changed after its training"):
        world.ready(endpoint)
    assert world.said(base) == "the base"


def test_only_a_released_version_answers_real_users(world: World) -> None:
    version = world.adapter("I am the first")
    for ref in (ModelRef.version(version.id), ModelRef.base(BASE)):
        with pytest.raises(NotReleasedError):
            world.controller.start(ref, LIVE)
    world.registry.allow(version.id)
    endpoint = world.ready(world.controller.start(ModelRef.version(version.id), LIVE))
    assert not endpoint.is_test


def test_the_licence_is_asked_first(world: World) -> None:
    version = world.adapter("I am the first")
    world.catalogue.block(version.id, "A made-up rule.")
    with pytest.raises(LicenceRefusedError, match="made-up rule"):
        world.controller.start(ModelRef.version(version.id), CHAT)


def test_models_that_are_not_here(world: World) -> None:
    with pytest.raises(LicenceRefusedError, match="not in the catalogue"):
        world.controller.start(ModelRef.base("nowhere"), CHAT)
    with pytest.raises(ModelNotFoundError):
        world.controller.start(ModelRef.version("nowhere"), CHAT)
    with pytest.raises(EndpointNotFoundError):
        world.controller.get("nowhere")


# --- corner cases of the issue ---


def test_a_server_that_crashes_while_loading_leaves_the_old_one_alone(world: World) -> None:
    good = world.adapter("I am the first")
    world.registry.allow(good.id)
    live = world.ready(world.controller.start(ModelRef.version(good.id), LIVE))
    before = world.servers()
    bad = world.adapter("breaks the server")
    endpoint = world.controller.start(ModelRef.version(bad.id), CHAT)
    with pytest.raises(StartFailedError, match="ended while it loaded"):
        world.ready(endpoint)
    assert world.said(live) == "I am the first"
    assert world.servers() == before
    assert world.controller.get(live.id).restarts == 0
    failed = world.controller.get(endpoint.id)
    assert (failed.state, failed.reason is None) == (EndpointState.FAILED, False)
    # It stays on the list with its reason, until somebody takes it off.
    assert failed in world.controller.endpoints()
    world.controller.stop(endpoint.id)
    assert [e.id for e in world.controller.endpoints()] == [live.id]


def test_one_bad_adapter_does_not_stop_the_others(world: World) -> None:
    """All three arrive before the first server has started."""
    ids = [world.adapter(w).id for w in ("I am the first", "breaks the server", "I am the third")]
    first, bad, third = (world.controller.start(ModelRef.version(i), TEST) for i in ids)
    assert world.said(world.ready(first)) == "I am the first"
    assert world.said(world.ready(third)) == "I am the third"
    with pytest.raises(StartFailedError):
        world.ready(bad)


def test_a_port_that_is_taken(world: World) -> None:
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        taken = other.getsockname()[1]
        ports = [taken, taken]
        world.free_port = lambda: ports.pop() if ports else free_port()
        endpoint = world.ready(world.controller.start(ModelRef.base(BASE), TEST))
        assert world.said(endpoint) == "the base"
        assert world.started() == 3
        # Callers never see the port of the server, so nothing changes for them.
        assert str(taken) not in endpoint.base_url


def test_too_little_memory_for_another_adapter(world: World) -> None:
    live = world.adapter("I am the first")
    world.registry.allow(live.id)
    world.set_memory(total=24 * GB, free=22 * GB, on_gpu=True)
    endpoint = world.ready(world.controller.start(ModelRef.version(live.id), LIVE))
    world.set_memory(total=24 * GB, free=300 * MB, on_gpu=True)
    second = world.adapter("I am the second")
    with pytest.raises(NotEnoughMemoryError, match="real users keeps running"):
        world.controller.start(ModelRef.version(second.id), CHAT)
    assert world.started() == 1
    assert world.said(endpoint) == "I am the first"


def test_too_little_memory_for_any_model(world: World) -> None:
    world.set_memory(total=16 * GB, free=400 * MB)
    with pytest.raises(NotEnoughMemoryError, match="400 MB is free"):
        world.controller.start(ModelRef.base(BASE), CHAT)
    world.add_base("too large", parameters=400_000_000_000)
    with pytest.raises(NotEnoughMemoryError, match="too much for this computer"):
        world.controller.start(ModelRef.base(BASE), CHAT)
    assert world.compute.programs == {}


def test_tests_share_the_memory_of_the_old_server(world: World) -> None:
    """There is no room for two servers, and only tests run. So the old one ends first."""
    world.set_memory(total=16 * GB, free=8 * GB)
    base = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    world.set_memory(total=16 * GB, free=200 * MB)
    version = world.adapter("I am the first")
    tuned = world.controller.start(ModelRef.version(version.id), CHAT)
    assert world.said(world.ready(tuned)) == "I am the first"
    assert world.said(base) == "the base"
    assert world.started() == 2
    assert len(world.servers()) == 1


def test_a_bad_adapter_in_the_same_memory_brings_the_old_one_back(world: World) -> None:
    world.set_memory(total=16 * GB, free=8 * GB)
    base = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    world.set_memory(total=16 * GB, free=200 * MB)
    bad = world.controller.start(ModelRef.version(world.adapter("breaks the server").id), CHAT)
    with pytest.raises(StartFailedError):
        world.ready(bad)
    assert world.said(base) == "the base"
    assert world.ready(base).state is EndpointState.READY


# --- watching ---


def test_a_server_that_stops_by_itself_starts_again(world: World) -> None:
    version = world.adapter("I am the first")
    endpoint = world.ready(world.controller.start(ModelRef.version(version.id), TEST))
    assert world.ask(endpoint, "fall over").status_code == 502
    # A server that falls over can still take a question for a moment, and that one is lost too.
    eventually(lambda: world.controller.get(endpoint.id).restarts == 1)
    assert world.said(endpoint) == "I am the first"  # It waited for the new server.
    again = world.ready(endpoint)
    assert (again.restarts, again.base_url) == (1, endpoint.base_url)


def test_a_server_that_stops_again_and_again(world: World) -> None:
    endpoint = world.ready(world.controller.start(ModelRef.base(BASE), TEST))

    def restarted(times: int) -> bool:
        return world.controller.get(endpoint.id).restarts == times

    for n in range(1, module.CRASHES + 1):
        world.ask(endpoint, "fall over")
        eventually(partial(restarted, n))
        world.ready(endpoint)
    world.ask(endpoint, "fall over")
    eventually(lambda: world.controller.get(endpoint.id).state is EndpointState.FAILED)
    failed = world.controller.get(endpoint.id)
    assert failed.state is EndpointState.FAILED
    assert failed.reason is not None
    assert "4 times within 10 minutes" in failed.reason
    assert world.ask(endpoint).status_code == 503
    # The user can try again. It is a new endpoint.
    assert world.controller.start(ModelRef.base(BASE), TEST).id != endpoint.id


def test_a_server_that_does_not_answer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    endpoint = world.ready(world.controller.start(ModelRef.base(BASE), TEST))
    monkeypatch.setattr(engines, "HEALTH_EVERY", 0.0)
    monkeypatch.setattr(engines, "DEAF_SECONDS", 0.2)
    monkeypatch.setattr(RunningServer, "is_healthy", lambda self: False)
    eventually(lambda: world.controller.get(endpoint.id).restarts == 1)


# --- ending ---


def test_stopping_frees_the_memory(world: World) -> None:
    base = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    version = world.adapter("I am the first")
    tuned = world.ready(world.controller.start(ModelRef.version(version.id), CHAT))
    assert world.controller.stop(tuned.id).state is EndpointState.STOPPED
    assert world.ask(tuned).status_code == 503
    assert world.said(base) == "the base"
    world.controller.stop(base.id)
    assert world.servers() == []
    assert world.controller.stop(base.id).state is EndpointState.STOPPED
    with pytest.raises(StartFailedError, match="stopped"):
        world.ready(base)
    assert world.controller.endpoints() == []


def test_stopping_while_it_loads(world: World) -> None:
    endpoint = world.controller.start(ModelRef.base(BASE), CHAT)
    waiting: list[BaseException] = []

    def wait() -> None:
        try:
            world.ready(endpoint)
        except StartFailedError as error:
            waiting.append(error)

    thread = threading.Thread(target=wait)
    thread.start()
    world.controller.stop(endpoint.id)
    thread.join(10)
    assert world.servers() == []
    assert len(waiting) in (0, 1)  # It can have been ready for a moment.


def test_a_model_for_a_test_makes_room_when_nobody_uses_it(
    workspace: Database, tmp_path: Path
) -> None:
    world = World(workspace, tmp_path, idle=0.5)
    try:
        version = world.adapter("I am the first")
        world.registry.allow(version.id)
        live = world.ready(world.controller.start(ModelRef.version(version.id), LIVE))
        test = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
        eventually(lambda: world.controller.get(test.id).state is EndpointState.SLEEPING)
        assert "Nobody used it" in (world.controller.get(test.id).reason or "")
        assert world.controller.get(live.id).state is EndpointState.READY
    finally:
        world.close()


def test_closing_the_app_ends_every_server(world: World) -> None:
    endpoint = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    world.controller.start(ModelRef.version(world.merged("I am merged").id), CHAT)
    world.controller.close()
    assert world.servers() == []
    assert world.controller.get(endpoint.id).state is EndpointState.STOPPED
    assert world.processes.from_before() == []


def test_a_server_that_was_left_behind_is_ended(world: World) -> None:
    """After a power cut or a crash of the engine, nobody has its key any more."""
    world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    keys = world.processes.from_before()
    assert len(keys) == len(world.servers()) == 1
    world.processes.end_forgotten([*keys, "sample:gone"])
    assert world.compute.find_program(keys[0]) is None


def test_waiting_has_an_end(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = threading.Event()
    start: Callable[..., object] = world.compute.start_program
    monkeypatch.setattr(
        world.compute, "start_program", lambda *a, **k: (gate.wait(10), start(*a, **k))[1]
    )
    endpoint = world.controller.start(ModelRef.base(BASE), TEST)
    with pytest.raises(StartFailedError, match="still loading"):
        world.controller.wait_until_ready(endpoint.id, timedelta(seconds=0.1))
    gate.set()
    world.ready(endpoint)


def test_an_adapter_that_this_server_cannot_load(world: World) -> None:
    version = world.adapter("I use DoRA", config=LORA | {"use_dora": True})
    endpoint = world.controller.start(ModelRef.version(version.id), CHAT)
    with pytest.raises(StartFailedError, match="DoRA"):
        world.ready(endpoint)


def test_a_model_that_reads_other_tokens_than_in_training(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by scenario 8 (#211): the model answered 6 of 24 questions right instead of 24."""
    check = {"text": "one two three", "tokens": [3, 3, 5]}
    monkeypatch.setattr(conversion, "_read_check", lambda file: check)
    first = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
    assert world.said(first) == "the base"
    world.controller.stop(first.id)
    check["tokens"] = [1, 3, 3, 5]
    second = world.controller.start(ModelRef.version(world.merged("I am merged").id), CHAT)
    with pytest.raises(StartFailedError, match="in other pieces than this model did"):
        world.ready(second)
    assert world.servers() == []

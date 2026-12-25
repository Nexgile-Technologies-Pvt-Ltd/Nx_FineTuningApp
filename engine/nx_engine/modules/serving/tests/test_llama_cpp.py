"""How the llama.cpp server is started, and what its log says when it does not start."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from nx_engine.contracts.serving import NotSupportedError, StartFailedError
from nx_engine.modules.serving.engines import Load, LoadedAdapter, LoadedModel
from nx_engine.modules.serving.llama_cpp import PORT_TAKEN, arguments, explain, find_device, prepare

LOAD = Load(
    model=LoadedModel(Path("/some, where/base.gguf"), 1),
    adapters=(
        LoadedAdapter("d1", Path("/some, where/one.gguf"), 1),
        LoadedAdapter("d2", Path("/some, where/two.gguf"), 1),
    ),
    context_tokens=4096,
    slots=2,
    cache_bytes=1,
    on_gpu=True,
)


def test_only_this_computer_can_reach_it_and_it_keeps_no_questions() -> None:
    line = " ".join(arguments(LOAD, 5001))
    assert "--host 127.0.0.1 --port 5001" in line
    assert "-lv 2" in line  # Warnings and errors only.
    assert "--no-slots" in line
    assert "--api-key" not in line  # Every user of the computer can read the arguments.
    # Never the switches that open a route or a tool.
    for switch in ("--props", "--metrics", "--slots ", "--tools", "--log-prompts-dir", "--path"):
        assert switch not in line


def test_the_context_is_shared_by_the_slots_and_adapters_start_switched_off() -> None:
    line = arguments(LOAD, 5001)
    assert line[line.index("-c") + 1] == "8192"
    assert line[line.index("--lora-scaled") + 1] == "one.gguf:0.0,two.gguf:0.0"
    assert "--device" not in line
    assert arguments(LOAD, 5001, "none")[-2:] == ["--device", "none"]


def test_two_servers_on_one_processor_leave_each_other_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_processor = replace(LOAD, on_gpu=False)
    for cores, threads in ((8, "4"), (1, "1"), (None, "1")):
        monkeypatch.setattr("os.cpu_count", lambda found=cores: found)
        line = arguments(on_processor, 5001, "none")
        assert line[line.index("--threads") + 1] == threads
    assert "--threads" not in arguments(LOAD, 5001)


def test_a_request_names_every_adapter() -> None:
    choose = prepare(["d1", "d2"])
    assert choose({"a": 1}, "d2") == {
        "a": 1,
        "lora": [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 1.0}],
    }
    assert choose({}, None) == {"lora": [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}]}


# Lines from llama.cpp b13710 on Linux, except those marked with "written by hand".
@pytest.mark.parametrize(
    ("code", "log", "words"),
    [
        (
            1,
            b"E llama_init_from_model: failed to initialize the context: std::bad_alloc",
            "memory was not enough",
        ),
        (-9, b"", "memory was not enough"),
        (1, b"E common_init_: failed to load lora adapter 'merged.gguf'", "adapter on its base"),
        (1, b"unknown model architecture: 'made-up'", "does not know this type"),  # by hand
        (
            127,
            b"llama-server: error while loading shared libraries: libgomp.so.1: cannot open",
            "libgomp.so.1",
        ),
        (
            1,
            b"llama-server: /lib64/libstdc++.so.6: version `GLIBCXX_3.4.30' not found",
            "too old for the model server",
        ),
        (0xC0000135, b"", "Windows did not find a part"),  # by hand
        (3, b"something new", r"code 3"),
    ],
)
def test_the_reason_is_in_words(code: int, log: bytes, words: str) -> None:
    error = explain(code, log)
    assert isinstance(error, StartFailedError | NotSupportedError)
    assert words in error.detail
    assert error.next_step


def test_a_port_that_is_taken_is_recognised() -> None:
    log = b"E srv start: couldn't bind HTTP server socket, hostname: 127.0.0.1, port: 9333"
    assert PORT_TAKEN.search(log)


def test_the_gpu_that_the_user_chose() -> None:
    """The format is that of `common_print_available_devices`. The GPUs are made up."""
    listed = (
        "Available devices:\n"
        "  Vulkan0: Sample GPU 24 GB (24564 MiB, 23000 MiB free)\n"
        "  Vulkan1: Sample GPU 8 GB (8192 MiB, 8000 MiB free)\n"
    )
    assert find_device(listed, "Sample GPU 8 GB") == "Vulkan1"
    assert find_device(listed, "Another GPU") is None
    twins = listed.replace("8 GB (8192", "24 GB (8192")
    assert find_device(twins, "Sample GPU 24 GB") is None

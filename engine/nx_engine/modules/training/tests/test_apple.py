"""What the launch says when the computer is a Mac. The Mac is played, and so is the worker."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from nx_engine.contracts.catalogue import ModelArchitecture
from nx_engine.contracts.training import Method, load_run_file
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, OTHER_STUDENT_ID, make_model
from nx_engine.fakes.compute import SERVER_TARGET_ID, workstation
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from ..apple import MLX_ADAPTER, mlx_problem
from .conftest import Lab
from .worker_compute import TINIEST_ID, TINY_ID, mac

Make = Callable[..., dict[str, Any]]


@pytest.fixture
def on_a_mac(lab: Lab) -> Lab:
    lab.compute.machine = mac()
    return lab


def options(lab: Lab) -> dict[str, Any]:
    found: dict[str, Any] = lab.get(
        "/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID
    )
    return found


def named(architecture: str) -> ModelArchitecture:
    return ModelArchitecture(
        name=architecture,
        layers=2,
        hidden_size=64,
        attention_heads=4,
        key_value_heads=2,
        intermediate_size=128,
        vocabulary_size=400,
        source_url="https://example.org/sample",
        read_on=date(2026, 12, 1),
    )


def test_the_run_file_differs_only_in_its_target(lab: Lab, choices: Make) -> None:
    body = choices(TINY_ID)
    files = []
    for machine in (workstation(), mac()):
        lab.compute.machine = machine
        files.append(load_run_file(lab.post("/plan", body)["candidates"][0]["run_file"]))
    nvidia, apple = files
    assert (nvidia.target.kind, apple.target.kind) == ("local_nvidia", "local_apple")
    assert nvidia.model_copy(update={"target": apple.target}) == apple


def test_the_options_name_what_a_mac_cannot_do(on_a_mac: Lab) -> None:
    here, server = options(on_a_mac)["targets"]
    assert here["uses_mlx"]
    assert [limit["choice"] for limit in here["limits"]] == [
        "dpo",
        "reinforcement",
        "on_policy_distillation",
        "bitsandbytes",
    ]
    assert all(limit["name"] and limit["reason"] for limit in here["limits"])
    assert not server["uses_mlx"]
    assert server["limits"] == []


def test_preference_tuning_is_blocked_on_a_mac_and_not_on_a_server(
    on_a_mac: Lab, choices: Make
) -> None:
    body = choices(TINY_ID) | {
        "stages": [
            {"method": Method.SFT, "dataset_version_id": CHAT_VERSION_ID},
            {"method": Method.DPO, "dataset_version_id": PREFERENCE_VERSION_ID},
        ]
    }
    (candidate,) = on_a_mac.post("/plan", body)["candidates"]
    assert not candidate["can_start"]
    assert not candidate["can_override"]
    assert candidate["problems"][0]["code"] == "training.dpo_needs_gpu_server"
    plan = on_a_mac.post("/plan", body | {"target_id": SERVER_TARGET_ID})
    assert plan["candidates"][0]["can_start"]


def test_quantised_weights_are_there_on_a_mac(on_a_mac: Lab, choices: Make) -> None:
    (candidate,) = on_a_mac.post("/plan", choices(TINY_ID))["candidates"]
    assert all(weights["available"] for weights in candidate["weights"])


def test_the_plan_says_where_the_adapter_can_be_used(on_a_mac: Lab, choices: Make) -> None:
    """The app converts a LoRA adapter from a Mac for other servers, and not a DoRA one."""
    plan = on_a_mac.post("/plan", choices(TINY_ID))
    assert MLX_ADAPTER not in plan["warnings"]
    dora = choices(TINY_ID, adapter={"type": "dora"})
    assert MLX_ADAPTER in on_a_mac.post("/plan", dora)["warnings"]
    elsewhere = choices(TINY_ID, adapter={"type": "dora"}, target_id=SERVER_TARGET_ID)
    assert MLX_ADAPTER not in on_a_mac.post("/plan", elsewhere)["warnings"]


# Which models MLX can load


def test_a_type_of_model_that_mlx_does_not_know_is_named_at_the_choice(
    on_a_mac: Lab, choices: Make
) -> None:
    folder = on_a_mac.catalogue.local_files(OPEN_STUDENT_ID).folder
    (folder / "config.json").write_text(json.dumps({"model_type": "sample_new_type"}))
    found = options(on_a_mac)
    reason = next(m for m in found["models"] if m["id"] == OPEN_STUDENT_ID)["mlx_reason"]
    assert "does not support this type of model (sample_new_type)" in reason
    assert OPEN_STUDENT_ID not in found["suggested"]

    (candidate,) = on_a_mac.post("/plan", choices(OPEN_STUDENT_ID))["candidates"]
    assert candidate["problems"][0]["code"] == "training.model_not_for_mlx"
    plan = on_a_mac.post("/plan", choices(OPEN_STUDENT_ID, target_id=SERVER_TARGET_ID))
    assert plan["candidates"][0]["can_start"]


@pytest.mark.parametrize(
    ("name", "known"),
    [
        ("Qwen3ForCausalLM", True),
        ("Qwen3_5ForConditionalGeneration", True),
        ("GptOssForCausalLM", True),
        ("MistralForCausalLM", True),
        ("SampleNewForCausalLM", False),
    ],
)
def test_before_the_download_the_name_of_the_architecture_decides(name: str, known: bool) -> None:
    model = replace(make_model("sample/one"), architecture=named(name))
    assert (mlx_problem(model, None) is None) is known
    assert mlx_problem(make_model("sample/two"), None) is None, "nobody knows its type yet"


# Memory


def test_too_little_memory_blocks_the_run_and_names_a_smaller_model(
    on_a_mac: Lab, choices: Make
) -> None:
    on_a_mac.compute.too_large = {OPEN_TEACHER_ID, OPEN_STUDENT_ID}
    body = choices(OPEN_TEACHER_ID)
    (candidate,) = on_a_mac.post("/plan", body)["candidates"]
    assert not candidate["can_start"]
    problem = candidate["problems"][0]
    assert problem["code"] == "compute.does_not_fit"
    # The 4B model does not fit either, so the next one after it is named.
    assert problem["next_step"].endswith(
        "Sample Other Student 3B is smaller, and fits with these settings."
    )
    assert OTHER_STUDENT_ID not in [c["model_id"] for c in body["candidates"]]


def test_nothing_is_named_when_nothing_smaller_fits(on_a_mac: Lab, choices: Make) -> None:
    on_a_mac.compute.too_large = {TINIEST_ID}
    (candidate,) = on_a_mac.post("/plan", choices(TINIEST_ID))["candidates"]
    assert candidate["problems"][0]["next_step"] == "Choose a smaller model."


# Macs that cannot train


def test_an_intel_mac_cannot_train_not_even_a_tiny_model(lab: Lab, choices: Make) -> None:
    lab.compute.machine = replace(mac(), architecture="x86_64", gpus=())
    (candidate,) = lab.post("/plan", choices(TINIEST_ID))["candidates"]
    problem = candidate["problems"][0]
    assert problem["code"] == "training.mac_cannot_train"
    assert "Intel processor" in problem["detail"]
    assert "GPU server" in problem["next_step"]


def test_an_old_macos_says_what_to_do(lab: Lab, choices: Make) -> None:
    lab.compute.machine = mac(
        can_train=False, problem="macOS 14 is too old for training.", next_step="Update macOS."
    )
    (candidate,) = lab.post("/plan", choices(TINIEST_ID))["candidates"]
    problem = candidate["problems"][0]
    assert (problem["detail"], problem["next_step"]) == (
        "macOS 14 is too old for training.",
        "Update macOS.",
    )

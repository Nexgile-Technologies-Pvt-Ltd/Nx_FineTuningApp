"""Adapters that were trained on a Mac. The real MLX-LM and PEFT were compared by hand, see
docs/decisions/E15.5.md."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from nx_engine.contracts.registry import FileRole
from nx_engine.contracts.serving import ModelRef, NotSupportedError, Purpose
from nx_engine.core.db import Database
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.serving import from_mlx
from nx_engine.modules.serving.tensor_files import read_head

from .support import World
from .test_conversion import sha

LAYER = "model.layers.0.self_attn.q_proj"
CONFIG: dict[str, Any] = {
    "fine_tune_type": "lora",
    "num_layers": 2,
    "lora_parameters": {"rank": 2, "scale": 1.5, "dropout": 0.0, "keys": ["self_attn.q_proj"]},
}


def file_of(**parts: np.ndarray[Any, Any]) -> bytes:
    """A safetensors file with the parts of one layer."""
    head: dict[str, object] = {"__metadata__": {"format": "mlx"}}
    data = b""
    for name, part in parts.items():
        kind = {"float32": "F32", "uint16": "BF16"}[part.dtype.name]
        end = len(data) + part.nbytes
        head[f"{LAYER}.{name}"] = {
            "dtype": kind,
            "shape": list(part.shape),
            "data_offsets": [len(data), end],
        }
        data += part.tobytes()
    text = json.dumps(head).encode()
    return len(text).to_bytes(8, "little") + text + data


def read(path: Path) -> dict[str, np.ndarray[Any, Any]]:
    with path.open("rb") as file:
        head = read_head(file)
        data = file.read()
    kinds: dict[str, Any] = {"F32": np.float32, "BF16": np.uint16}
    return {
        name: np.frombuffer(data[slice(*part["data_offsets"])], kinds[part["dtype"]]).reshape(
            part["shape"]
        )
        for name, part in head.items()
    }


def test_the_change_of_the_weights_stays_the_same(tmp_path: Path) -> None:
    numbers = np.random.default_rng(1)
    a = numbers.random((5, 2), np.float32)  # inputs × rank
    b = numbers.random((2, 3), np.float32)  # rank × outputs
    path = tmp_path / "adapter.safetensors"
    path.write_bytes(file_of(lora_a=a, lora_b=b))
    settings = from_mlx.as_peft(CONFIG)
    from_mlx.rewrite(path)
    new = read(path)
    new_a = new[f"base_model.model.{LAYER}.lora_A.weight"]
    new_b = new[f"base_model.model.{LAYER}.lora_B.weight"]
    rank, alpha = settings["r"], settings["lora_alpha"]
    assert isinstance(rank, int)
    assert isinstance(alpha, float)
    # PEFT adds B·A × alpha ÷ r to weights that are outputs × inputs, MLX-LM (A·B)ᵀ × scale.
    np.testing.assert_allclose(new_b @ new_a * (alpha / rank), (a @ b).T * 1.5, rtol=1e-6)
    assert settings["target_modules"] == ["q_proj"]


def test_numbers_with_16_bits_are_not_rounded(tmp_path: Path) -> None:
    a = np.arange(10, dtype=np.uint16).reshape(5, 2)
    path = tmp_path / "adapter.safetensors"
    path.write_bytes(file_of(lora_a=a))
    from_mlx.rewrite(path)
    (new,) = read(path).values()
    assert (new == a.T).all()


@pytest.mark.parametrize(
    "config",
    [
        {**CONFIG, "fine_tune_type": "dora"},
        {**CONFIG, "fine_tune_type": "full"},
        {**CONFIG, "lora_parameters": {"rank": 2}},
        {"fine_tune_type": "lora"},
    ],
)
def test_other_kinds_are_refused(config: dict[str, Any]) -> None:
    with pytest.raises(NotSupportedError, match="trained on a Mac"):
        from_mlx.as_peft(config)


def test_a_block_of_experts_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "adapter.safetensors"
    path.write_bytes(file_of(lora_a=np.zeros((4, 5, 2), np.float32)))
    with pytest.raises(NotSupportedError, match="every part"):
        from_mlx.rewrite(path)


def test_a_version_from_a_mac_answers(workspace: Database, tmp_path: Path) -> None:
    """The whole way: the files in the registry, the conversion, the server."""
    world = World(workspace, tmp_path)
    try:
        content = file_of(lora_a=np.zeros((5, 2), np.float32), lora_b=np.zeros((2, 5), np.float32))
        files = (
            world.file("adapters.safetensors", content, FileRole.ADAPTER),
            world.file("adapter_config.json", json.dumps(CONFIG).encode(), FileRole.ADAPTER_CONFIG),
        )
        assert files[0].digest == sha(content)
        version = world.add("mac", replace(sample_new_version("mac"), files=files))
        endpoint = world.controller.start(ModelRef.version(version.id), Purpose.TEST_CHAT)
        world.controller.wait_until_ready(endpoint.id, world.patience)
        assert world.ask(endpoint).status_code == 200
    finally:
        world.close()

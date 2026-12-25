"""The adapter: adding it to a model, writing it and reading it.

The files are those of MLX-LM itself, `adapters.safetensors` and `adapter_config.json`, so every
program that uses MLX-LM can load them.
"""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import mlx.core as mx
import mlx.nn as nn
import numpy as np
from mlx.utils import tree_flatten, tree_unflatten
from mlx_lm.models.switch_layers import QuantizedSwitchLinear, SwitchLinear
from mlx_lm.tuner.utils import linear_to_lora_layers
from nx_engine.contracts.training import Adapter, BaseModelRef, write_atomic
from nx_trainer.checkpoints import read_json
from nx_trainer.failures import WorkerFailure
from safetensors import safe_open
from safetensors.numpy import save_file

WEIGHTS = "adapters.safetensors"
CONFIG = "adapter_config.json"
_LINEAR = (nn.Linear, nn.QuantizedLinear, SwitchLinear, QuantizedSwitchLinear)


def new_settings(model: Any, adapter: Adapter) -> dict[str, Any]:
    """What MLX-LM calls `lora_parameters`. It multiplies by `scale`, which is alpha / rank."""
    return {
        "rank": adapter.rank,
        "scale": adapter.alpha / adapter.rank,
        "dropout": adapter.dropout,
        "keys": _layers_to_tune(model, adapter.target_modules),
    }


def _layers_to_tune(model: Any, wanted: str | tuple[str, ...]) -> list[str]:
    """Their names inside one block of the model, such as `self_attn.q_proj`.

    "all-linear" means what it means for PEFT: every linear layer except the output layer, which
    is not in a block.
    """
    names = {
        name
        for block in model.layers
        for name, layer in block.named_modules()
        if isinstance(layer, _LINEAR) or hasattr(layer, "to_lora")
    }
    if isinstance(wanted, str):
        found = names
    else:
        found = {n for n in names if any(n == w or n.endswith("." + w) for w in wanted)}
        missing = [w for w in wanted if not any(n == w or n.endswith("." + w) for n in names)]
        if missing:
            known = sorted({name.rpartition(".")[2] for name in names})
            raise WorkerFailure(
                "layers_not_found",
                f"This model has no layer named {missing[0]!r}. It has: {', '.join(known)}.",
                'Choose layers from this list, or "all-linear".',
            )
    if not found:
        raise WorkerFailure(
            "layers_not_found",
            "This model has no layer that an adapter can be added to.",
            "Choose another base model.",
        )
    return sorted(found)


def add_adapter(model: Any, settings: dict[str, Any]) -> None:
    """Afterwards only the adapter can be trained."""
    model.freeze()
    linear_to_lora_layers(model, len(model.layers), settings)


def write_adapter(
    folder: Path, model: Any, settings: dict[str, Any], base: BaseModelRef, weights_bits: int
) -> None:
    write_arrays(folder / WEIGHTS, dict(tree_flatten(model.trainable_parameters())))
    config = {
        "fine_tune_type": "lora",
        "num_layers": len(model.layers),
        "lora_parameters": settings,
        # MLX-LM does not read these. They say what the adapter belongs to.
        "base_model": base.model_dump(),
        "weights_bits": weights_bits,
    }
    write_atomic(folder / CONFIG, json.dumps(config, indent=2) + "\n")


def read_settings(folder: Path) -> dict[str, Any]:
    """The whole settings file of an existing adapter."""
    config = read_json(folder / CONFIG)
    if config is None or config.get("fine_tune_type") != "lora":
        raise WorkerFailure(
            "adapter_not_for_mlx",
            "The adapter to start from was not made by MLX, so a Mac cannot go on from it.",
            "Choose an adapter that was trained on a Mac, or a GPU server as the target.",
        )
    return config


def read_weights(folder: Path, model: Any) -> None:
    """Every trained value must be there, and fit."""
    there = read_arrays(folder / WEIGHTS)
    wanted = dict(tree_flatten(model.trainable_parameters()))
    if {name: value.shape for name, value in there.items()} != {
        name: value.shape for name, value in wanted.items()
    }:
        raise WorkerFailure(
            "adapter_does_not_fit",
            "The adapter to start from has other layers than this base model.",
            "Choose the base model of the adapter, or start without an adapter.",
        )
    model.update(tree_unflatten(list(there.items())))


def write_arrays(path: Path, arrays: dict[str, Any]) -> None:
    """With the library of safetensors itself, because it says so when the disk is full."""
    path.parent.mkdir(parents=True, exist_ok=True)
    save_file({name: np.array(value) for name, value in arrays.items()}, path)


def read_arrays(path: Path) -> dict[str, Any]:
    with safe_open(path, framework="numpy") as file:
        return {name: mx.array(file.get_tensor(name)) for name in file.keys()}  # noqa: SIM118

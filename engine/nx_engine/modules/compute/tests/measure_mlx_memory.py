# mypy: ignore-errors
"""Measures the memory of a training step with MLX, with the code of the worker for a Mac.

    cd workers/mlx
    uv run python ../../engine/nx_engine/modules/compute/tests/measure_mlx_memory.py <result.json>

On a Mac it trains on the GPU, and elsewhere on the processor (`uv sync --extra cpu`). The models
have the sizes of real ones and random weights, because the content of a weight changes nothing
about its size. Each case runs in a process of its own. `test_estimates_for_a_mac.py` compares the
formulas with the result. It says nothing about speed or quality."""

from __future__ import annotations

import contextlib
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SHAPES: dict[str, dict[str, Any]] = {
    # From the config.json of each model. "Qwen3-4B, 4 layers" is made up, to see a wide model.
    "SmolLM2-135M": {
        "model_type": "llama",
        "hidden_size": 576,
        "intermediate_size": 1536,
        "num_attention_heads": 9,
        "num_key_value_heads": 3,
        "head_dim": 64,
        "num_hidden_layers": 30,
        "vocab_size": 49_152,
        "tie_word_embeddings": True,
    },
    "Qwen3-0.6B": {
        "model_type": "qwen3",
        "hidden_size": 1024,
        "intermediate_size": 3072,
        "num_attention_heads": 16,
        "num_key_value_heads": 8,
        "head_dim": 128,
        "num_hidden_layers": 28,
        "vocab_size": 151_936,
        "tie_word_embeddings": True,
    },
    "Qwen3-4B, 4 layers": {
        "model_type": "qwen3",
        "hidden_size": 2560,
        "intermediate_size": 9728,
        "num_attention_heads": 32,
        "num_key_value_heads": 8,
        "head_dim": 128,
        "num_hidden_layers": 4,
        "vocab_size": 151_936,
        "tie_word_embeddings": True,
    },
}
COMMON = {"rms_norm_eps": 1e-6, "rope_theta": 1e6, "max_position_embeddings": 32_768}
SMOL, SMALL, WIDE = SHAPES
CASES: list[dict[str, Any]] = [
    {"model": SMOL, "rows": 1, "tokens": 512},
    {"model": SMOL, "rows": 4, "tokens": 512},
    {"model": SMOL, "rows": 2, "tokens": 1024},
    {"model": SMOL, "rows": 1, "tokens": 512, "saves": False},
    {"model": SMOL, "rows": 4, "tokens": 512, "saves": False},
    {"model": SMOL, "rows": 8, "tokens": 256},
    {"model": SMOL, "rows": 1, "tokens": 2048},
    {"model": SMOL, "rows": 1, "tokens": 2048, "saves": False},
    {"model": SMOL, "rows": 4, "tokens": 512, "rank": 64},
    {"model": SMOL, "rows": 4, "tokens": 512, "rank": 64, "saves": False},
    {"model": SMOL, "rows": 4, "tokens": 512, "bits": 4},
    {"model": SMOL, "rows": 4, "tokens": 512, "bits": 8},
    {"model": SMOL, "rows": 4, "tokens": 512, "type": "dora"},
    {"model": SMOL, "rows": 4, "tokens": 512, "type": "dora", "saves": False},
    {"model": SMOL, "rows": 4, "tokens": 512, "type": "none"},
    {"model": SMALL, "rows": 1, "tokens": 512},
    {"model": SMALL, "rows": 2, "tokens": 1024},
    {"model": SMALL, "rows": 1, "tokens": 2048},
    {"model": SMALL, "rows": 1, "tokens": 512, "saves": False},
    {"model": SMALL, "rows": 1, "tokens": 1024, "bits": 4},
    {"model": WIDE, "rows": 1, "tokens": 512},
    {"model": WIDE, "rows": 1, "tokens": 1024},
    {"model": WIDE, "rows": 1, "tokens": 1024, "saves": False},
    {"model": WIDE, "rows": 2, "tokens": 512, "saves": False},
    {"model": WIDE, "rows": 1, "tokens": 512, "bits": 4},
]


def measure(case: dict[str, Any]) -> dict[str, Any]:
    import importlib

    import mlx.core as mx
    import mlx.optimizers as optim
    from mlx.utils import tree_map
    from mlx_lm.utils import quantize_model
    from nx_engine.contracts.training import Adapter, AdapterType
    from nx_mlx.adapter import add_adapter, new_settings
    from nx_mlx.mlx_backend import Steps, memory_parts, save_memory

    if not mx.metal.is_available():
        mx.set_default_device(mx.cpu)
    config = SHAPES[case["model"]] | COMMON
    module = importlib.import_module(f"mlx_lm.models.{config['model_type']}")
    model = module.Model(module.ModelArgs.from_dict(config))
    kind = AdapterType(case.get("type", "lora"))
    whole = kind is AdapterType.NONE
    dtype = mx.float32 if whole else mx.bfloat16
    model.update(tree_map(lambda value: (value * 0.02).astype(dtype), model.parameters()))
    if (bits := case.get("bits", 16)) != 16:
        model, _ = quantize_model(model, dict(config), 64, bits)
    mx.eval(model.parameters())
    mx.clear_cache()
    if not whole:
        rank = case.get("rank", 16)
        wanted = Adapter(type=kind, rank=rank, alpha=2 * rank)
        add_adapter(model, new_settings(model, wanted), kind)
    if case.get("saves", True):
        save_memory(model)
    optimizer = optim.AdamW(learning_rate=1e-4, bias_correction=True)
    optimizer.init(model.trainable_parameters())
    mx.eval(model.trainable_parameters(), optimizer.state)
    model.train()
    steps = Steps(model, optimizer, 1.0)
    ids = mx.random.randint(0, config["vocab_size"], (case["rows"], case["tokens"]))
    arrays = (ids, ids)  # Every token counts, as in continued pretraining. Nothing needs more.
    with contextlib.suppress(ImportError):  # Until the worker takes the scores in parts.
        from nx_mlx.scores import places_that_count

        arrays += (mx.array(places_that_count(ids.tolist())),)
    mx.eval(arrays)
    mx.reset_peak_memory()
    started = time.perf_counter()
    for _ in range(2):
        _, gradients = steps.add(*arrays, 1 / ids.size, None)
        steps.apply(gradients, 1e-4)
        del gradients
    seconds = (time.perf_counter() - started) / 2
    parts = memory_parts(model, optimizer, whole=whole)
    return case | {"seconds": round(seconds, 2), "bytes": parts, "process": whole_process()}


def whole_process() -> str | None:
    """What macOS counts for this process, with Python, MLX and Metal in it."""
    if sys.platform != "darwin":
        return None
    said = subprocess.run(["footprint", str(os.getpid())], capture_output=True, text=True).stdout
    return " ".join(line.strip() for line in said.splitlines() if "phys_footprint" in line)


def main(result: Path) -> None:
    import mlx.core as mx

    found = []
    for case in CASES:
        done = subprocess.run(
            [sys.executable, __file__, "--case", json.dumps(case)], capture_output=True, text=True
        )
        said = done.stdout.strip().splitlines()
        one = (
            json.loads(said[-1]) if done.returncode == 0 else case | {"problem": done.stderr[-300:]}
        )
        print(json.dumps(one), flush=True)
        found.append(one)
    info = mx.device_info() if mx.metal.is_available() else {}
    computer = {
        "device": info.get("device_name", f"processor, {platform.machine()}"),
        "system": platform.platform(),
        "memory_bytes": info.get("memory_size"),
        "limit_bytes": info.get("max_recommended_working_set_size"),
        "mlx": mx.__version__,
    }
    result.write_text(json.dumps({"computer": computer, "cases": found}, indent=1) + "\n", "utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "--case":
        print(json.dumps(measure(json.loads(sys.argv[2]))))
    else:
        main(Path(sys.argv[1]))

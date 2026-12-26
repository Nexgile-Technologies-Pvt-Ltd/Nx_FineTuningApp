# mypy: ignore-errors
"""Measures the memory of a training step with MLX, with the code of the worker for a Mac.

    cd workers/mlx
    uv run python ../../engine/nx_engine/modules/compute/tests/measure_mlx_memory.py real <file>
    uv run python ../../engine/nx_engine/modules/compute/tests/measure_mlx_memory.py small <file>

"real" takes the sizes of real models and needs the GPU of a Mac. "small" takes 200 small models of
many forms, and also runs on a processor (`uv sync --extra cpu`), because the work inside the
layers fills the same memory there. Only the scores for the words differ, so these models know few
words. All weights are random, because their content changes nothing about their size. Each case
runs in a process of its own. `test_estimates_for_a_mac.py` compares the formulas with the results
in `measured_on_a_mac.json` and `counted_with_mlx.json`. It says nothing about speed or quality."""

from __future__ import annotations

import contextlib
import json
import os
import platform
import random
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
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
    # Also made up: a layer of Llama 3.1 8B, twice, with few words. So that its large steps fit.
    "Llama-3.1-8B, 2 layers": {
        "model_type": "llama",
        "hidden_size": 4096,
        "intermediate_size": 14_336,
        "num_attention_heads": 32,
        "num_key_value_heads": 8,
        "head_dim": 128,
        "num_hidden_layers": 2,
        "vocab_size": 8192,
        "tie_word_embeddings": True,
    },
    "Llama-3.1-8B, 8 layers": {
        "model_type": "llama",
        "hidden_size": 4096,
        "intermediate_size": 14_336,
        "num_attention_heads": 32,
        "num_key_value_heads": 8,
        "head_dim": 128,
        "num_hidden_layers": 8,
        "vocab_size": 8192,
        "tie_word_embeddings": True,
    },
    # The sizes of Gemma 3 1B in the layers of Llama, for its heads of 256 numbers.
    "Heads of 256 numbers": {
        "model_type": "llama",
        "hidden_size": 1152,
        "intermediate_size": 6912,
        "num_attention_heads": 4,
        "num_key_value_heads": 1,
        "head_dim": 256,
        "num_hidden_layers": 26,
        "vocab_size": 8192,
        "tie_word_embeddings": True,
    },
}
COMMON = {"rms_norm_eps": 1e-6, "rope_theta": 1e6, "max_position_embeddings": 32_768}
SMOL, SMALL, WIDE, LARGE, DEEP, HEADS = SHAPES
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
    {"model": WIDE, "rows": 1, "tokens": 2048, "bits": 4},
    {"model": LARGE, "rows": 1, "tokens": 512},
    {"model": LARGE, "rows": 1, "tokens": 1024},
    {"model": LARGE, "rows": 1, "tokens": 2048},
    {"model": LARGE, "rows": 1, "tokens": 4096, "bits": 4},
    {"model": LARGE, "rows": 1, "tokens": 1024, "saves": False},
    {"model": LARGE, "rows": 1, "tokens": 2048, "bits": 4, "saves": False},
    {"model": DEEP, "rows": 1, "tokens": 512, "bits": 4},
    {"model": DEEP, "rows": 1, "tokens": 1024, "bits": 4},
    {"model": DEEP, "rows": 1, "tokens": 2048, "bits": 4},
    {"model": DEEP, "rows": 1, "tokens": 512, "bits": 4, "saves": False},
    {"model": DEEP, "rows": 1, "tokens": 1024, "bits": 4, "saves": False},
    {"model": HEADS, "rows": 1, "tokens": 512},
    {"model": HEADS, "rows": 1, "tokens": 1024},
    {"model": HEADS, "rows": 1, "tokens": 2048},
    {"model": HEADS, "rows": 1, "tokens": 3072},
    {"model": HEADS, "rows": 1, "tokens": 1024, "saves": False},
]


def small_cases() -> list[dict[str, Any]]:
    """The same ones each time."""
    dice = random.Random(136)
    cases = []
    for kind, bits, saves, count in [
        ("lora", 16, True, 40),
        ("lora", 16, False, 40),
        ("lora", 4, True, 10),
        ("lora", 4, False, 10),
        ("dora", 16, True, 25),
        ("dora", 16, False, 25),
        ("none", 16, True, 25),
        ("none", 16, False, 25),
    ]:
        for _ in range(count):
            heads = dice.choice([4, 8, 16])
            shape = {
                "model_type": dice.choice(["llama", "qwen3"]),
                "hidden_size": dice.choice([128, 256, 384, 512]),
                "intermediate_size": dice.choice([256, 512, 1024, 1536]),
                "num_attention_heads": heads,
                "num_key_value_heads": dice.choice([heads // 4, heads // 2, heads]),
                "head_dim": dice.choice([16, 32, 64]),
                "num_hidden_layers": dice.choice([2, 4, 8, 12] if saves else [2, 3, 4, 6]),
                "vocab_size": 256,
                "tie_word_embeddings": True,
            }
            work = {"rows": dice.choice([1, 1, 2]), "tokens": dice.choice([128, 256, 384])}
            how = {"type": kind, "bits": bits, "saves": saves, "rank": dice.choice([2, 8, 16, 32])}
            cases.append({"shape": shape} | work | how)
    return cases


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
    config = (case.get("shape") or SHAPES[case["model"]]) | COMMON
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
    found = {"bytes": {name: size for name, size in parts.items() if size}}
    if process := whole_process():
        found |= {"seconds": round(seconds, 2), "process": process}
    return case | found


def whole_process() -> str | None:
    """What macOS counts for this process, with Python, MLX and Metal in it."""
    if sys.platform != "darwin":
        return None
    said = subprocess.run(["footprint", str(os.getpid())], capture_output=True, text=True).stdout
    return " ".join(line.strip() for line in said.splitlines() if "phys_footprint" in line)


def _alone(case: dict[str, Any]) -> dict[str, Any]:
    done = subprocess.run(
        [sys.executable, __file__, "--case", json.dumps(case)], capture_output=True, text=True
    )
    said = done.stdout.strip().splitlines()
    one = json.loads(said[-1]) if done.returncode == 0 else case | {"problem": done.stderr[-300:]}
    print(json.dumps(one), flush=True)
    return one


def main(which: str, result: Path) -> None:
    import mlx.core as mx

    if which == "real":
        found = [_alone(case) for case in CASES]
    else:
        with ThreadPoolExecutor(os.cpu_count()) as pool:
            found = list(pool.map(_alone, small_cases()))
    info = mx.device_info() if mx.metal.is_available() else {}
    computer = {
        "device": info.get("device_name", f"processor, {platform.machine()}"),
        "system": platform.platform(),
        "memory_bytes": info.get("memory_size"),
        "limit_bytes": info.get("max_recommended_working_set_size"),
        "mlx": mx.__version__,
    }
    lines = ",\n".join(json.dumps(one) for one in found)
    head = f'"computer": {json.dumps(computer)}'
    if which == "real":
        head += f',\n"shapes": {json.dumps(SHAPES)}'
    text = f'{{{head},\n"cases": [\n{lines}\n]}}\n'
    result.write_text(text, "utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "--case":
        print(json.dumps(measure(json.loads(sys.argv[2]))))
    else:
        main(sys.argv[1], Path(sys.argv[2]))

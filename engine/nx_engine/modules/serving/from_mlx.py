"""Turns an adapter that was trained on a Mac into the form that every other program reads.

MLX-LM and PEFT keep the same numbers in another way (mlx-lm 0.32.2, `tuner/lora.py`):

| | MLX-LM | PEFT |
| --- | --- | --- |
| Name | `<layer>.lora_a` | `base_model.model.<layer>.lora_A.weight` |
| A | inputs × rank | rank × inputs |
| B | rank × outputs | outputs × rank |
| Strength | `scale` | `lora_alpha` ÷ `r` |
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from nx_engine.contracts.serving import NotSupportedError
from nx_engine.modules.serving.tensor_files import read_head

_BYTES = {"F64": 8, "F32": 4, "F16": 2, "BF16": 2}
_PARTS = {".lora_a": ".lora_A.weight", ".lora_b": ".lora_B.weight"}


def _refused(what: str) -> NotSupportedError:
    return NotSupportedError(
        f"This adapter was trained on a Mac, and {what}.",
        next_step="Train the version again with LoRA.",
    )


def is_from_mlx(config: Mapping[str, object]) -> bool:
    return "peft_type" not in config and "fine_tune_type" in config


def as_peft(config: Mapping[str, object]) -> dict[str, object]:
    """The settings of the adapter in the words of PEFT."""
    kind = config.get("fine_tune_type")
    if kind != "lora":
        raise _refused(f"the model server cannot load its kind (“{kind}”)")
    settings = config.get("lora_parameters")
    settings = settings if isinstance(settings, Mapping) else {}
    rank, scale, keys = settings.get("rank"), settings.get("scale"), settings.get("keys")
    if not isinstance(rank, int) or not isinstance(scale, int | float) or rank < 1:
        raise _refused("its settings are not complete")
    names = [str(key).rpartition(".")[2] for key in keys] if isinstance(keys, list) else []
    return {
        "peft_type": "LORA",
        "r": rank,
        "lora_alpha": scale * rank,
        "bias": "none",
        "target_modules": sorted(set(names)),
    }


def rewrite(weights: Path) -> None:
    """Put the file in the form of PEFT in its own place. The numbers do not change."""
    with weights.open("rb") as file:
        head = read_head(file)
        start = file.tell()
    if not head:
        raise _refused("its file is empty")
    old = np.memmap(weights, dtype=np.uint8, mode="r", offset=start)
    new_head: dict[str, object] = {}
    parts: list[np.ndarray[tuple[int, ...], np.dtype[np.uint8]]] = []
    at = 0
    for name, tensor in sorted(head.items()):
        ending = name[-7:]
        shape, (begin, end) = tensor["shape"], tensor["data_offsets"]
        width = _BYTES.get(tensor["dtype"])
        if ending not in _PARTS or width is None or len(shape) != 2:
            # For example the experts of a model, which MLX-LM keeps in one block.
            raise _refused("the model server cannot load every part of it")
        rows, columns = shape
        parts.append(old[begin:end].reshape(rows, columns, width).transpose(1, 0, 2))
        size = end - begin
        new_head[f"base_model.model.{name[:-7]}{_PARTS[ending]}"] = {
            "dtype": tensor["dtype"],
            "shape": [columns, rows],
            "data_offsets": [at, at + size],
        }
        at += size
    text = json.dumps(new_head).encode()
    text += b" " * (-len(text) % 8)  # The numbers start at a multiple of eight.
    made = weights.with_suffix(".new")
    with made.open("wb") as file:
        file.write(len(text).to_bytes(8, "little") + text)
        for part in parts:
            file.write(np.ascontiguousarray(part).tobytes())
    del old, parts, part  # Windows does not replace a file that is still mapped.
    made.replace(weights)

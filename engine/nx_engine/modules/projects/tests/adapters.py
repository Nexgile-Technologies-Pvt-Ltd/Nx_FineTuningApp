"""Writes tiny adapters with numbers that can be worked out by hand."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import numpy as np

type Matrix = list[list[float]]


def tensor_file(tensors: Mapping[str, Any], kind: str = "F32") -> bytes:
    """https://github.com/huggingface/safetensors#format"""
    head: dict[str, object] = {"__metadata__": {"format": "pt"}}
    body = b""
    for name, numbers in tensors.items():
        array = np.array(numbers, dtype=np.float32)
        raw = array.tobytes() if kind == "F32" else _half(array)
        head[name] = {
            "dtype": kind,
            "shape": list(array.shape),
            "data_offsets": [len(body), len(body) + len(raw)],
        }
        body += raw
    text = json.dumps(head).encode()
    return len(text).to_bytes(8, "little") + text + body


def _half(array: Any) -> bytes:
    """BF16 is the upper half of a 32-bit number."""
    return bytes((array.view(np.uint32) >> 16).astype(np.uint16).tobytes())


def peft_name(layer: int, module: str, side: str) -> str:
    return f"base_model.model.model.layers.{layer}.{module}.lora_{side}.weight"


def peft(parts: Mapping[tuple[int, str], tuple[Matrix, Matrix]]) -> dict[str, Matrix]:
    """For each layer and module: A (rank x inputs) and B (outputs x rank)."""
    return {
        peft_name(layer, module, side): matrix
        for (layer, module), pair in parts.items()
        for side, matrix in zip("AB", pair, strict=True)
    }


SETTINGS = {"peft_type": "LORA", "r": 1, "lora_alpha": 2, "use_rslora": False}

TINY = peft(
    {
        # B·A = [[3, 4], [0, 0]], so its norm is 5. The scale 2/1 makes it 10.
        (0, "self_attn.q_proj"): ([[3.0, 4.0]], [[1.0], [0.0]]),
        # B·A = [[0, 6], [0, 8]], so 10, and with the scale 20.
        (2, "self_attn.q_proj"): ([[0.0, 2.0]], [[3.0], [4.0]]),
        # B·A = [[7.5, 0], [0, 0]], so 15 with the scale. The layer: √(20² + 15²) = 25.
        (2, "mlp.down_proj"): ([[7.5, 0.0]], [[1.0], [0.0]]),
    }
)
"""By hand: layer 0 changes by 10, layer 1 not at all, and layer 2 by 25."""


def _story(first: int, sizes: list[int]) -> dict[str, Matrix]:
    """An adapter whose three modules change by these numbers, in parts of 64, and by 3/4 and 1/2."""
    shares = {"self_attn.q_proj": 1.0, "self_attn.v_proj": 0.75, "mlp.down_proj": 0.5}
    return peft(
        {
            (first + place, module): ([[share * size / 64, 0.0]], [[1.0], [0.0]])
            for place, size in enumerate(sizes)
            for module, share in shares.items()
        }
    )


STORY_SETTINGS = SETTINGS | {"lora_alpha": 1}
STORY_LAYERS = 16
STORY = _story(4, [32, 34, 37, 42, 46, 53, 59, 67, 83, 134, 102, 70])
"""It leaves out layers 0 to 3, and changes layer 13 most."""
STORY_BEFORE = _story(0, [20, 21, 20, 22, 23, 24, 24, 26, 27, 29, 30, 33, 36, 34, 31, 28])
"""It covers every layer, and changes them far more evenly."""

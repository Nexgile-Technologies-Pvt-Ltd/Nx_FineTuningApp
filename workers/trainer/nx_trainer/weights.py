"""Writes files of weights in the safetensors format, one weight at a time.

The library of safetensors first puts the whole file into memory. That is fine for an adapter,
and not for a whole model, which can be larger than the memory that is free. The format:
https://huggingface.co/docs/safetensors/index#format
"""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

HALF = {"bfloat16": "BF16", "float16": "F16"}
"""Numbers in 16 bits, by the names that a model's settings and the safetensors format use."""


def write_tensors(
    path: Path,
    parts: Mapping[str, tuple[str, tuple[int, ...]]],
    read: Callable[[str], Any],
    made_by: str,
) -> None:
    """`parts` gives the type and the shape of each value, and `read` the value itself as an
    array of NumPy."""
    header: dict[str, Any] = {"__metadata__": {"format": made_by}}
    place = 0
    for name, (kind, shape) in parts.items():
        size = math.prod(shape) * _bits(kind) // 8
        header[name] = {"dtype": kind, "shape": shape, "data_offsets": [place, place + size]}
        place += size
    text = json.dumps(header).encode()
    text += b" " * (-len(text) % 8)
    with path.open("wb") as out:
        out.write(struct.pack("<Q", len(text)) + text)
        for name, (kind, shape) in parts.items():
            value = np.ascontiguousarray(read(name))
            if value.nbytes != math.prod(shape) * _bits(kind) // 8:
                raise ValueError(f"{name} has another size than its header says")
            out.write(value.data)


def kind_of(value: Any) -> str:
    """The name that safetensors uses for the type of an array of NumPy."""
    return {"f": "F", "u": "U", "i": "I"}[value.dtype.kind] + str(8 * value.dtype.itemsize)


def _bits(kind: str) -> int:
    return int("".join(letter for letter in kind if letter.isdigit()))


def write_in_16_bits(source: Path, target: Path, dtype: str) -> None:
    """A copy of a file of weights, with those of 32 bits in 16. `dtype` is a key of `HALF`."""
    # Only the environment of a worker has this library.
    from safetensors import safe_open  # type: ignore[import-not-found]

    with safe_open(source, framework="numpy") as weights:
        parts = {}
        for name in weights.keys():  # noqa: SIM118 - it is a file, and not a dictionary.
            part = weights.get_slice(name)
            kind = part.get_dtype()
            parts[name] = (HALF[dtype] if kind == "F32" else kind, tuple(part.get_shape()))

        def read(name: str) -> Any:
            value = weights.get_tensor(name)
            if value.dtype != np.float32:
                return value
            return value.astype(np.float16) if dtype == "float16" else to_bfloat16(value)

        write_tensors(target, parts, read, str((weights.metadata() or {}).get("format", "pt")))


def to_bfloat16(value: Any) -> Any:
    """The nearest numbers in bfloat16, which NumPy does not have. They are the upper half of a
    number in 32 bits, and a tie goes to the even one, as in PyTorch."""
    bits = value.view(np.uint32) if value.ndim else np.atleast_1d(value).view(np.uint32)
    return ((bits + 0x7FFF + ((bits >> 16) & 1)) >> 16).astype(np.uint16)

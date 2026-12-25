"""Reads one tensor after the other from a safetensors file.

The format: eight bytes with the length of the header, the header as JSON, then the numbers.
https://github.com/huggingface/safetensors#format
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, BinaryIO

import numpy as np
import numpy.typing as npt

type Numbers = npt.NDArray[np.float64]

MOST_HEADER = 100_000_000
"""The limit that the format sets."""
MOST_NUMBERS = 500_000_000
"""A single tensor of an adapter is far smaller. More would fill the memory."""

_KINDS: dict[str, tuple[type[np.generic], int]] = {
    "F64": (np.float64, 8),
    "F32": (np.float32, 4),
    "F16": (np.float16, 2),
    # numpy has no such kind. Its bits are the upper half of a 32-bit number.
    "BF16": (np.uint16, 2),
}


class BadTensorsError(ValueError):
    """The file is not what it says. The text goes to the screen."""


@dataclass(frozen=True, slots=True)
class Tensor:
    kind: str
    shape: tuple[int, ...]
    begin: int
    end: int


class Tensors:
    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        size = file.seek(0, 2)
        file.seek(0)
        start = file.read(8)
        length = int.from_bytes(start, "little")
        if len(start) < 8 or length > min(MOST_HEADER, size - 8):
            raise BadTensorsError("it does not begin with a header")
        try:
            head = json.loads(file.read(length))
        except (ValueError, RecursionError) as error:
            raise BadTensorsError("its header cannot be read") from error
        if not isinstance(head, dict):
            raise BadTensorsError("its header cannot be read")
        self._first = 8 + length
        head.pop("__metadata__", None)
        self._all = {
            str(name): _tensor(str(name), entry, size - self._first) for name, entry in head.items()
        }

    def __iter__(self) -> Iterator[str]:
        return iter(self._all)

    def __contains__(self, name: object) -> bool:
        return name in self._all

    def shape(self, name: str) -> tuple[int, ...]:
        return self._all[name].shape

    def read(self, name: str) -> Numbers:
        tensor = self._all[name]
        if tensor.kind not in _KINDS:
            raise BadTensorsError(f"“{name[:80]}” has numbers of the kind “{tensor.kind[:20]}”")
        if math.prod(tensor.shape) > MOST_NUMBERS:
            raise BadTensorsError(f"“{name[:80]}” is too large for a part of an adapter")
        kind, _ = _KINDS[tensor.kind]
        self._file.seek(self._first + tensor.begin)
        raw = np.frombuffer(self._file.read(tensor.end - tensor.begin), dtype=kind)
        if tensor.kind == "BF16":
            raw = (raw.astype(np.uint32) << 16).view(np.float32)
        numbers = raw.astype(np.float64).reshape(tensor.shape)
        if not np.isfinite(numbers).all():
            raise BadTensorsError(f"“{name[:80]}” holds a value that is not a finite number")
        return numbers


def _tensor(name: str, entry: Any, room: int) -> Tensor:
    wrong = BadTensorsError(f"its header describes “{name[:80]}” wrongly")
    try:
        kind, shape = entry["dtype"], tuple(entry["shape"])
        begin, end = entry["data_offsets"]
    except (KeyError, TypeError, ValueError) as error:
        raise wrong from error
    numbers = (*shape, begin, end)
    if not isinstance(kind, str) or not all(type(one) is int and one >= 0 for one in numbers):
        raise wrong
    if not begin <= end <= room:
        raise wrong
    if kind in _KINDS and end - begin != math.prod(shape) * _KINDS[kind][1]:
        raise wrong
    return Tensor(kind=kind, shape=shape, begin=begin, end=end)

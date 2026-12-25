"""The head of a safetensors file: names, sizes and places, without the numbers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, BinaryIO

from nx_engine.contracts.serving import NotSupportedError

MAX_HEADER_BYTES = 100_000_000
"""The limit of the safetensors format."""


def read_head(file: BinaryIO) -> dict[str, dict[str, Any]]:
    """Each part with its `dtype`, `shape` and `data_offsets`. The numbers begin where the
    reading ends."""
    length = int.from_bytes(file.read(8), "little")
    if not 2 <= length <= MAX_HEADER_BYTES:
        raise NotSupportedError("The weights of this model are not a safetensors file.")
    head: dict[str, dict[str, Any]] = json.loads(file.read(length))
    head.pop("__metadata__", None)
    return head


def open_binary(path: Path) -> BinaryIO:
    return path.open("rb")

"""Reads the header of a safetensors file and checks it as strictly as the format asks.

The format: https://github.com/huggingface/safetensors#format. Nothing in such a file can run.
A file that passes holds only a list of tensors and their numbers, with no byte left over.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, BinaryIO

MOST_HEADER = 100_000_000
"""The limit of the official reader, `MAX_HEADER_SIZE`."""

BITS: Mapping[str, int] = {
    "F4": 4, "F6_E2M3": 6, "F6_E3M2": 6, "BOOL": 8, "U8": 8, "I8": 8, "F8_E5M2": 8,
    "F8_E4M3": 8, "F8_E8M0": 8, "F8_E4M3FNUZ": 8, "F8_E5M2FNUZ": 8, "I16": 16, "U16": 16,
    "F16": 16, "BF16": 16, "I32": 32, "U32": 32, "F32": 32, "F64": 64, "I64": 64, "U64": 64,
    "C64": 64,
}  # fmt: skip
WHOLE_NUMBERS = frozenset({"F16", "BF16", "F32", "F64"})
"""Types in which one stored number is one parameter. Packed weights hold several in one."""


class HeaderError(ValueError):
    """This is not a safetensors file, or it is damaged. The text says what does not fit."""


@dataclass(frozen=True, slots=True)
class Header:
    names: frozenset[str]
    types: frozenset[str]
    numbers: int
    """How many numbers the file holds."""


def read_header(file: BinaryIO, size: int) -> Header:
    """Read and check the header. `size` is the size of the whole file."""
    start = file.read(8)
    if len(start) < 8:
        raise HeaderError("it is too short")
    length = int.from_bytes(start, "little")
    if length > MOST_HEADER or 8 + length > size:
        raise HeaderError("it does not begin with a header")
    raw = file.read(length)
    if len(raw) != length or raw[:1] != b"{":
        raise HeaderError("it does not begin with a header")
    try:
        entries = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_repeats)
    except (ValueError, RecursionError) as error:
        raise HeaderError("its header cannot be read") from error
    extra = entries.pop("__metadata__", {})
    if not isinstance(extra, dict) or not all(isinstance(v, str) for v in extra.values()):
        raise HeaderError("its header has notes that are not text")
    parts = sorted(_part(name, entry) for name, entry in entries.items())
    end = 0
    for begin, stop, name, _, _ in parts:
        if begin != end:
            raise HeaderError(f"there is a gap or an overlap before the tensor “{name[:80]}”")
        end = stop
    if 8 + length + end != size:
        raise HeaderError("its size does not match its header")
    return Header(
        names=frozenset(entries),
        types=frozenset(kind for _, _, _, kind, _ in parts),
        numbers=sum(count for _, _, _, _, count in parts),
    )


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a name is there twice")
    return found


def _part(name: str, entry: Any) -> tuple[int, int, str, str, int]:
    """Where the tensor begins and ends, its name, its type and how many numbers it holds."""
    try:
        kind, shape, (begin, stop) = entry["dtype"], entry["shape"], entry["data_offsets"]
        whole = all(type(n) is int and n >= 0 for n in (*shape, begin, stop))
        count = math.prod(shape)
        fits = whole and (stop - begin) * 8 == count * BITS[kind]
    except (KeyError, TypeError, ValueError) as error:
        raise HeaderError(f"the tensor “{name[:80]}” is not described correctly") from error
    if not fits:
        raise HeaderError(f"the tensor “{name[:80]}” does not have the size that it should have")
    return begin, stop, name, kind, count

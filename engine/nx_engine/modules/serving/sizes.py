"""How large a model may be here, and how exact its weights are.

The precision follows from the total memory, not from what is free at the moment. Whether a
model can be loaded right now is another question. A version keeps the precision of its first
start (`forms.py`), so it answers in production as it did in its tests.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import BinaryIO

from nx_engine.contracts.compute import Gpu, Machine
from nx_engine.contracts.serving import NotEnoughMemoryError, NotSupportedError
from nx_engine.modules.serving.conversion import BYTES_PER_WEIGHT, Precision
from nx_engine.modules.serving.tensor_files import read_head

GB = 1024**3
CONTEXT_TOKENS = 8192
"""For each request (proposed). A model that was made for less gets less."""
SLOTS = 2
"""Requests that are answered at the same time (proposed)."""
GPU_SHARE = 0.85
"""Of the memory of a GPU (proposed). The screen and other programs need some."""
PROCESSOR_SHARE = 0.5
"""Of the memory of the computer (proposed). People go on working beside it."""
FIXED_BYTES = GB // 2
SPARE_SHARE = 0.05
"""As in the estimates of `compute`: for the driver, and space lost between blocks."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Shape:
    """What decides how much memory a model needs."""

    parameters: int
    cache_values: int
    """Numbers that the model keeps for each token of a request."""
    longest: int
    """Tokens that the model was made for."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    precision: Precision
    context_tokens: int
    slots: int
    on_gpu: bool
    bytes: int
    cache_bytes: int
    """The part of `bytes` for the context of the requests."""


def read_shape(config: Mapping[str, object], parameters: int) -> Shape:
    """From `config.json`. Models that also see pictures keep these values one level down."""
    inner = config.get("text_config")
    if isinstance(inner, Mapping):
        config = {**config, **inner}

    def number(*names: str) -> int | None:
        for name in names:
            value = config.get(name)
            if isinstance(value, int) and value > 0:
                return value
        return None

    layers = number("num_hidden_layers", "n_layer")
    hidden = number("hidden_size", "n_embd")
    heads = number("num_attention_heads", "n_head")
    if layers is None or hidden is None or heads is None:
        raise NotSupportedError("The description of this model does not say how large it is.")
    kept = number("num_key_value_heads") or heads
    size = number("head_dim") or hidden // heads
    return Shape(
        parameters=parameters,
        cache_values=2 * layers * kept * size,
        longest=number("max_position_embeddings", "n_positions") or CONTEXT_TOKENS,
    )


def count_parameters(weights: BinaryIO) -> int:
    """From the head of a safetensors file. The weights themselves are not read."""
    return sum(math.prod(part["shape"]) for part in read_head(weights).values())


def needed(shape: Shape, precision: Precision, context_tokens: int, slots: int) -> int:
    """Weights, the cache with 16-bit numbers, and what the driver and the system keep."""
    weights = shape.parameters * BYTES_PER_WEIGHT[precision]
    cache = cache_bytes(shape, context_tokens, slots)
    return FIXED_BYTES + int((weights + cache) * (1 + SPARE_SHARE))


def cache_bytes(shape: Shape, context_tokens: int, slots: int) -> int:
    return shape.cache_values * 2 * context_tokens * slots


def context_of(shape: Shape) -> int:
    """Tokens for each request, when there is enough memory."""
    return min(CONTEXT_TOKENS, shape.longest)


def choose(
    shape: Shape, machine: Machine, gpu: Gpu | None, *, only: Precision | None = None
) -> Plan:
    """The most exact weights that leave enough memory for the rest of the computer, or exactly
    the wanted ones."""
    context = context_of(shape)
    places: list[tuple[bool, float, tuple[Precision, ...]]] = []
    if gpu is not None and gpu.can_serve and gpu.memory_total_bytes:
        places.append((True, gpu.memory_total_bytes * GPU_SHARE, tuple(Precision)))
    # Numbers with 16 bits are slow on a processor, and no more exact than anyone can see.
    limit = (machine.memory_total_bytes or 0) * PROCESSOR_SHARE or math.inf
    places.append((False, limit, (only,) if only else (Precision.Q8, Precision.Q4)))
    for on_gpu, limit, precisions in places:
        for precision, tokens in [
            *((p, context) for p in precisions),
            (Precision.Q4, min(context, CONTEXT_TOKENS // 2)),
        ]:
            if only not in (None, precision):
                continue
            size = needed(shape, precision, tokens, SLOTS)
            if size <= limit:
                return Plan(
                    precision=precision,
                    context_tokens=tokens,
                    slots=SLOTS,
                    on_gpu=on_gpu,
                    bytes=size,
                    cache_bytes=cache_bytes(shape, tokens, SLOTS),
                )
    if only not in (None, Precision.Q4):
        size = needed(shape, only, context, SLOTS)
        raise NotEnoughMemoryError(
            f"This model needs about {text(size)} with {only.value} weights. That is too much for "
            "this computer.",
            next_step="Make a smaller build of this version, or use a GPU server.",
        )
    least = needed(shape, Precision.Q4, min(context, CONTEXT_TOKENS // 2), SLOTS)
    raise NotEnoughMemoryError(
        f"This model needs about {text(least)}, even with 4-bit weights. That is too much for "
        "this computer.",
        next_step="Use a smaller model, or a GPU server.",
    )


def free(plan: Plan, machine: Machine, gpu: Gpu | None) -> int | None:
    """What is free now in the memory that this plan uses. None when nobody knows."""
    if plan.on_gpu:
        return gpu.memory_free_bytes if gpu else None
    return machine.memory_free_bytes


def text(size: int) -> str:
    return f"{size / GB:.1f} GB" if size >= GB else f"{size / 1024**2:.0f} MB"

"""How much an adapter changes each part of a model.

LoRA adds the product of two small matrices to a weight matrix: `scale · B · A`. The size of this
change is its Frobenius norm, the square root of the sum of all squared changes. It comes from
two matrices that are only as large as the rank, so the product itself is never built:

    ‖B·A‖² = sum of (BᵀB) ∘ (A·Aᵀ)

The parts of a layer change different weights, so their squares add up to the one of the layer.

Two formats are read, both in the versions that the workers use:

- PEFT 0.22.0: `lora_A` is rank x inputs, `lora_B` is outputs x rank, and the scale is `alpha / rank`,
  or `alpha / sqrt(rank)` with `use_rslora` (`tuners/lora/layer.py`, `get_delta_weight`).
- MLX-LM 0.32.2: `lora_a` is inputs x rank, `lora_b` is rank x outputs, and the scale is written in
  the settings (`tuner/lora.py`, `fuse`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from .tensors import BadTensorsError, Numbers, Tensors


class NotMeasurableError(ValueError):
    """The adapter is fine, but its file alone does not say how much it changes."""


@dataclass(frozen=True, slots=True)
class Part:
    """One weight matrix that the adapter changes."""

    layer: int | None
    """None for what stands outside the layers, such as the embedding."""
    module: str
    size: float
    rank: int


@dataclass(frozen=True, slots=True)
class Change:
    parts: tuple[Part, ...]
    not_measured: tuple[str, ...]
    """What the file replaces as a whole. How much that changes, only the old weights can tell."""

    @property
    def total(self) -> float:
        return combined(part.size for part in self.parts)


def combined(sizes: Any) -> float:
    return math.sqrt(math.fsum(size * size for size in sizes))


_PAIR = re.compile(
    r"^(?P<path>.+)\.(?:(?P<peft>lora_(?:embedding_)?)(?P<side>[AB])(?:\.weight)?"
    r"|lora_(?P<mlx>[ab]))$"
)
_BEGINNINGS = ("base_model.model.", "model.", "language_model.", "transformer.")


def measure(tensors: Tensors, settings: Mapping[str, Any]) -> Change:
    if settings.get("use_dora") or settings.get("fine_tune_type") == "dora":
        raise NotMeasurableError(
            "This adapter was made with DoRA, which also rescales the weights of the model."
        )
    pairs: dict[str, dict[str, str]] = {}
    is_mlx: dict[str, bool] = {}
    others: set[str] = set()
    for name in tensors:
        found = _PAIR.match(name)
        if not found:
            others.add(name)
            continue
        path = found["path"]
        pairs.setdefault(path, {})[(found["side"] or found["mlx"]).lower()] = name
        is_mlx[path] = found["mlx"] is not None
    parts = []
    for path, sides in pairs.items():
        if set(sides) != {"a", "b"}:
            raise BadTensorsError(f"“{path[:80]}” has only one half of its change")
        down, up = _matrices(tensors.read(sides["a"]), tensors.read(sides["b"]), is_mlx[path], path)
        rank = down.shape[0]
        scale = _mlx_scale(settings) if is_mlx[path] else _peft_scale(settings, path, rank)
        layer, module = place(path)
        parts.append(Part(layer, module, abs(scale) * size_of(down, up), rank))
    if not parts:
        raise NotMeasurableError("The file of this adapter has no LoRA matrices.")
    parts.sort(key=lambda part: (part.layer is None, part.layer or 0, part.module))
    return Change(tuple(parts), tuple(sorted(_without_ending(name) for name in others)))


def size_of(down: Numbers, up: Numbers) -> float:
    """The Frobenius norm of `up @ down`."""
    inner = float(np.sum((up.T @ up) * (down @ down.T)))
    return math.sqrt(max(0.0, inner))


def place(path: str) -> tuple[int | None, str]:
    """`base_model.model.model.layers.7.self_attn.q_proj` is `self_attn.q_proj` of layer 7."""
    words = path.split(".")
    at = next((i for i, word in enumerate(words) if word.isascii() and word.isdigit()), None)
    if at is not None and at + 1 < len(words) and len(words[at]) <= 6:
        return int(words[at]), ".".join(words[at + 1 :])
    return None, _short(path)


def _short(path: str) -> str:
    shortened = True
    while shortened:
        shortened = False
        for beginning in _BEGINNINGS:
            if path.startswith(beginning):
                path, shortened = path.removeprefix(beginning), True
    return path


def _without_ending(name: str) -> str:
    return _short(name.removesuffix(".weight"))


def _matrices(a: Numbers, b: Numbers, is_mlx: bool, path: str) -> tuple[Numbers, Numbers]:
    """Both as in PEFT: rank x inputs, and outputs x rank."""
    if is_mlx:
        if a.ndim != 2 or b.ndim != 2:
            raise NotMeasurableError(f"“{path[:80]}” has a shape that this chart does not know.")
        a, b = a.T, b.T
    elif a.ndim > 2 and a.ndim == b.ndim and b.shape[2:] == (1,) * (b.ndim - 2):
        # A convolution. The squares add up in the same way.
        a, b = a.reshape(a.shape[0], -1), b.reshape(b.shape[0], -1)
    if a.ndim != 2 or b.ndim != 2 or a.shape[0] != b.shape[1] or a.shape[0] == 0:
        raise BadTensorsError(f"the two halves of “{path[:80]}” do not fit together")
    return a, b


def _mlx_scale(settings: Mapping[str, Any]) -> float:
    inner = settings.get("lora_parameters")
    return _number(inner.get("scale") if isinstance(inner, dict) else None, "scale")


def _peft_scale(settings: Mapping[str, Any], path: str, rank: int) -> float:
    if settings.get("peft_type", "LORA") != "LORA":
        raise NotMeasurableError("This adapter is not a LoRA adapter.")
    alpha = _number(_own_alpha(settings, path), "lora_alpha")
    return alpha / (math.sqrt(rank) if settings.get("use_rslora") else rank)


_NAME = re.compile(r"[\w.-]+")


def _own_alpha(settings: Mapping[str, Any], path: str) -> Any:
    """A module can have its own `alpha`. PEFT reads the names as patterns. The file may come from
    outside, and a pattern can run for hours, so only plain names are read here."""
    own = settings.get("alpha_pattern") or {}
    if not isinstance(own, dict):
        raise NotMeasurableError("The settings of this adapter cannot be read.")
    inside = path.removeprefix("base_model.model.")
    for name, alpha in own.items():
        plain = str(name).removeprefix("^").replace("\\.", ".")
        if not _NAME.fullmatch(plain):
            raise NotMeasurableError(
                "This adapter has its own settings for some modules, written as a pattern that "
                "this chart does not read."
            )
        # PEFT matches the whole path, or its end after a dot.
        if inside == plain or (not str(name).startswith("^") and inside.endswith(f".{plain}")):
            return alpha
    return settings.get("lora_alpha")


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise NotMeasurableError(f"The settings of this adapter do not say “{name}”.")
    return float(value)

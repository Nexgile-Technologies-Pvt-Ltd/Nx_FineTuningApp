"""What every kind of model server has in common, whether llama.cpp or vLLM."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class LoadedAdapter:
    digest: str
    """Of the weights that the registry has checked. The door chooses it by this."""
    path: Path
    size_bytes: int


@dataclass(frozen=True, slots=True)
class LoadedModel:
    path: Path
    size_bytes: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Load:
    """One model with its adapters, ready to be loaded. Every file in it was checked."""

    model: LoadedModel
    adapters: tuple[LoadedAdapter, ...] = ()
    context_tokens: int
    """For each request."""
    slots: int
    """Requests that are answered at the same time."""
    on_gpu: bool
    device: str | None = None

"""How vLLM starts at the other places. On this computer, `vllm.py` starts it."""

from __future__ import annotations

from nx_engine.modules.serving.outside.base import ADAPTER, Facts

BASE = "base"
"""The name of the model without an adapter."""
TUNED = "tuned"
"""The base model with the adapter of the version."""
MOST_TOKENS = 32768
"""For each request (proposed). A model that was made for less gets less. More context leaves less
memory of the GPU for other requests."""
AT_ONCE = 32
"""Requests that the app sends to one copy at the same time (proposed). More wait here."""
GPU_SHARE = "0.9"
"""Of the memory of the GPU. Nothing else uses it there."""

CLOSED = {
    # Nothing leaves the container: no figures for the makers, no downloads.
    "VLLM_NO_USAGE_STATS": "1",
    "DO_NOT_TRACK": "1",
    "HF_HUB_OFFLINE": "1",
    # An adapter cannot be loaded or changed while it runs.
    "VLLM_ALLOW_RUNTIME_LORA_UPDATING": "False",
}


def most_tokens(facts: Facts) -> int | None:
    return None if facts.context_tokens is None else min(MOST_TOKENS, facts.context_tokens)


def arguments(facts: Facts, folder: str, *, port: int, gpus: int) -> list[str]:
    tokens = most_tokens(facts)
    adapter = [
        "--enable-lora",
        *("--max-lora-rank", str(rank_place(facts.adapter_rank))),
        *("--lora-modules", f"{TUNED}={folder}/{ADAPTER}"),
    ]
    return [
        *("serve", folder),
        *("--host", "0.0.0.0", "--port", str(port)),  # noqa: S104 - a container with a guard
        *("--served-model-name", BASE),
        *("--load-format", "safetensors"),
        *(("--max-model-len", str(tokens)) if tokens else ()),
        *("--tensor-parallel-size", str(gpus)),
        *("--gpu-memory-utilization", GPU_SHARE),
        "--language-model-only",
        "--disable-fastapi-docs",
        "--disable-uvicorn-access-log",
        *(adapter if facts.is_adapter else ()),
    ]


def rank_place(rank: int | None) -> int:
    """vLLM allows only these sizes for the largest adapter."""
    return next((size for size in (8, 16, 32, 64, 128, 256, 320, 512) if size >= (rank or 64)), 512)

# mypy: ignore-errors
"""Counts the memory of a training step without a GPU and without weights.

Run it by hand with the environment of the worker (torch, transformers, trl, peft):

    python count_training_memory.py counted_memory.json

PyTorch runs the real code of the step with tensors that have a size and no content.
Every block of memory is counted from the moment it is made until nothing uses it.
Six real runs of the worker on a processor gave the same numbers to within 4 %, see
docs/decisions/E15.4.md. test_estimates.py compares the formulas with the result.
"""

from __future__ import annotations

import gc
import json
import sys
import warnings
import weakref
from pathlib import Path
from typing import Any

import torch
from peft import LoraConfig, get_peft_model
from torch._subclasses.fake_tensor import FakeTensorMode
from torch.utils._python_dispatch import TorchDispatchMode
from torch.utils._pytree import tree_leaves
from transformers import AutoModelForCausalLM, LlamaConfig
from trl.kernels import chunked_logprob
from trl.trainer import utils

SHAPES: dict[str, dict[str, Any]] = {
    # From the config.json of each model. "layers" is lower where a full count takes minutes.
    "SmolLM2-135M": {
        "hidden_size": 576,
        "intermediate_size": 1536,
        "num_attention_heads": 9,
        "num_key_value_heads": 3,
        "head_dim": 64,
        "num_hidden_layers": 30,
        "vocab_size": 49_152,
        "tie_word_embeddings": True,
    },
    "Qwen3-0.6B": {
        "hidden_size": 1024,
        "intermediate_size": 3072,
        "num_attention_heads": 16,
        "num_key_value_heads": 8,
        "head_dim": 128,
        "num_hidden_layers": 28,
        "vocab_size": 151_936,
        "tie_word_embeddings": True,
    },
    "Qwen3-4B": {
        "hidden_size": 2560,
        "intermediate_size": 9728,
        "num_attention_heads": 32,
        "num_key_value_heads": 8,
        "head_dim": 128,
        "num_hidden_layers": 36,
        "vocab_size": 151_936,
        "tie_word_embeddings": True,
    },
    "Qwen3-8B": {
        "hidden_size": 4096,
        "intermediate_size": 12_288,
        "num_attention_heads": 32,
        "num_key_value_heads": 8,
        "head_dim": 128,
        "num_hidden_layers": 36,
        "vocab_size": 151_936,
        "tie_word_embeddings": False,
    },
    "Qwen3-32B": {
        "hidden_size": 5120,
        "intermediate_size": 25_600,
        "num_attention_heads": 64,
        "num_key_value_heads": 8,
        "head_dim": 128,
        "num_hidden_layers": 64,
        "vocab_size": 151_936,
        "tie_word_embeddings": False,
    },
}
CASES: list[dict[str, Any]] = [
    {"model": "SmolLM2-135M", "rows": 4, "tokens": 512},
    {"model": "SmolLM2-135M", "rows": 4, "tokens": 512, "triton": False},
    {"model": "SmolLM2-135M", "rows": 4, "tokens": 512, "checkpointing": False},
    {"model": "Qwen3-0.6B", "rows": 2, "tokens": 2048},
    {"model": "Qwen3-0.6B", "rows": 2, "tokens": 2048, "triton": False},
    {"model": "Qwen3-0.6B", "rows": 2, "tokens": 2048, "checkpointing": False, "rank": 64},
    {"model": "Qwen3-4B", "rows": 4, "tokens": 4096},
    {"model": "Qwen3-4B", "rows": 1, "tokens": 1024},
    {"model": "Qwen3-8B", "rows": 2, "tokens": 2048},
    {"model": "Qwen3-8B", "rows": 2, "tokens": 2048, "triton": False},
    {"model": "Qwen3-32B", "rows": 1, "tokens": 8192},
]


class Counter(TorchDispatchMode):
    """Follows every block of memory, in steps of 512 bytes like PyTorch on a GPU."""

    def __init__(self) -> None:
        super().__init__()
        self.blocks: dict[int, int] = {}
        self.now = self.peak = 0

    def __torch_dispatch__(self, func: Any, types: Any, args: Any = (), kwargs: Any = None) -> Any:
        result = func(*args, **(kwargs or {}))
        for value in tree_leaves(result):
            if isinstance(value, torch.Tensor) and value.device.type != "meta":
                self._add(value.untyped_storage())
        return result

    def _add(self, storage: Any) -> None:
        key = storage._cdata
        if key in self.blocks:
            return
        size = (storage.nbytes() + 511) // 512 * 512
        self.blocks[key] = size
        self.now += size
        self.peak = max(self.peak, self.now)
        weakref.finalize(storage, self._gone, key)

    def _gone(self, key: int) -> None:
        self.now -= self.blocks.pop(key, 0)


def _apply(self: Any, fn: Any, recurse: bool = True) -> Any:
    """`Module.to` for tensors without content, which PyTorch cannot swap."""
    for child in self.children():
        child._apply(fn)
    for name, value in list(self._parameters.items()):
        if value is not None:
            with torch.no_grad():
                moved = torch.nn.Parameter(fn(value.detach()), requires_grad=value.requires_grad)
            self._parameters[name] = moved
    for name, value in list(self._buffers.items()):
        if value is not None:
            self._buffers[name] = fn(value)
    return self


class _Kernels:
    """The GPU program changes the block in place, so it needs no memory of its own."""

    def __getitem__(self, key: Any) -> Any:
        return lambda *args, **kwargs: None

    @staticmethod
    def cdiv(a: int, b: int) -> int:
        return -(-a // b)


REAL = {
    name: getattr(chunked_logprob, name)
    for name in ("_use_triton", "_forward_kernel", "_backward_kernel", "_addmm_fp32")
}


def _as_on(triton: bool) -> None:
    for name, value in REAL.items():
        setattr(chunked_logprob, name, value)
    if triton:
        chunked_logprob._use_triton = lambda device: True
        chunked_logprob._forward_kernel = chunked_logprob._backward_kernel = _Kernels()
        chunked_logprob.triton = _Kernels
        chunked_logprob._addmm_fp32 = lambda *args: None


def count(
    model: str,
    rows: int,
    tokens: int,
    *,
    checkpointing: bool = True,
    triton: bool = True,
    rank: int = 16,
) -> dict[str, int]:
    """The bytes of the weights, of the adapter, and of what the step adds at its highest."""
    _as_on(triton)
    config = LlamaConfig(**SHAPES[model])
    config._attn_implementation = "sdpa"
    counter = Counter()
    with FakeTensorMode(allow_non_fake_inputs=True), counter:
        torch.set_default_dtype(torch.bfloat16)
        base = AutoModelForCausalLM.from_config(config)
        torch.set_default_dtype(torch.float32)
        base.tie_weights()
        gc.collect()
        weights = counter.now
        utils.add_fused_lm_head(base, outputs=("log_probs", "entropy", "is_top1"))
        for value in base.parameters():
            value.requires_grad = False
        settings = LoraConfig(r=rank, target_modules="all-linear", task_type="CAUSAL_LM")
        tuned = get_peft_model(base, settings)
        gc.collect()
        adapter = counter.now - weights
        if checkpointing:
            tuned.gradient_checkpointing_enable({"use_reentrant": False})
            tuned.enable_input_require_grads()
        tuned.train()
        words = torch.ones((rows, tokens), dtype=torch.long)
        mask = torch.ones_like(words)
        gc.collect()
        before, counter.peak = counter.now, counter.now
        with torch.autocast("cpu", dtype=torch.bfloat16):
            output = tuned(input_ids=words, attention_mask=mask, labels=words, fused_lm_head=True)
        loss = output.loss
        del output
        loss.backward()
        activations = counter.peak - before
    return {"weights": weights, "adapters": adapter, "activations": activations}


def main() -> None:
    warnings.filterwarnings("ignore")
    torch.nn.Module._apply = _apply
    result = []
    for case in CASES:
        result.append({**case, **count(**case)})
        print(result[-1], flush=True)
    text = json.dumps({"torch": torch.__version__, "shapes": SHAPES, "counts": result}, indent=1)
    Path(sys.argv[1]).write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

"""Builds a tiny model with random weights, for tests. It proves only that the code works."""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nx_trainer.testing import make_tokenizer


def build(folder: Path, texts: Sequence[str], *, bits: int = 16, seed: int = 0) -> None:
    """A folder as it comes from Hugging Face. With 8 or 4 bits, as MLX-LM converts it."""
    import mlx.core as mx
    from mlx.utils import tree_flatten, tree_map
    from mlx_lm.models.qwen2 import Model, ModelArgs
    from mlx_lm.utils import quantize_model

    tokenizer = make_tokenizer(texts)
    tokenizer.save_pretrained(folder)
    config: dict[str, Any] = {
        "architectures": ["Qwen2ForCausalLM"],
        "model_type": "qwen2",
        "hidden_size": 64,
        "intermediate_size": 128,
        "num_hidden_layers": 2,
        "num_attention_heads": 4,
        "num_key_value_heads": 2,
        "rms_norm_eps": 1e-6,
        "rope_theta": 1e6,
        "max_position_embeddings": 512,
        "vocab_size": len(tokenizer),
        "tie_word_embeddings": False,
        "eos_token_id": tokenizer.eos_token_id,
    }
    model = Model(ModelArgs.from_dict(config))
    key = mx.random.key(seed)

    def random(value: Any) -> Any:
        nonlocal key
        key, now = mx.random.split(key)
        # The output layer stays frozen while an adapter trains. With the usual small numbers in
        # it, a model this narrow could never be sure of a token.
        numbers = mx.random.normal(value.shape, key=now) * (0.2 if value.ndim > 1 else 0)
        return (numbers + (value.ndim == 1 and value.shape[0] == 64)).astype(mx.bfloat16)

    model.update(tree_map(random, model.parameters()))
    if bits != 16:
        model, config = quantize_model(model, config, 64, bits)
    mx.save_safetensors(
        str(folder / "model.safetensors"),
        dict(tree_flatten(model.parameters())),
        {"format": "pt" if bits == 16 else "mlx"},
    )
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")

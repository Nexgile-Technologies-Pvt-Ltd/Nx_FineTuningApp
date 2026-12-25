"""Builds a tiny model with random weights, for tests. It proves only that the code works.

    python mini_model.py <folder> <file with texts> [width] [vocabulary] [seed]

The engine's tests call it like this, because PyTorch is only in the environment of the worker.
"""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nx_trainer.environment import SETTINGS
from nx_trainer.testing import TEMPLATE, make_tokenizer


def build(
    folder: Path,
    texts: Sequence[str],
    *,
    width: int = 64,
    vocabulary: int = 400,
    seed: int = 0,
    template: str = TEMPLATE,
    response_template: dict[str, Any] | None = None,
) -> None:
    """Writes the model with a chat template. The tokenizer learns its words from `texts`."""
    os.environ.update(SETTINGS)  # the libraries read these when they are imported
    import torch
    from transformers import Qwen2Config, Qwen2ForCausalLM

    fast = make_tokenizer(texts, vocabulary, template)
    if response_template is not None:
        fast.response_template = response_template  # saved with the tokenizer
    fast.save_pretrained(folder)
    torch.manual_seed(seed)
    model = Qwen2ForCausalLM(
        Qwen2Config(
            vocab_size=len(fast),
            hidden_size=width,
            intermediate_size=2 * width,
            num_hidden_layers=2,
            num_attention_heads=4,
            num_key_value_heads=2,
            max_position_embeddings=512,
            eos_token_id=fast.eos_token_id,
            pad_token_id=fast.pad_token_id,
            bos_token_id=None,
            # The output layer stays frozen while an adapter trains. With the usual small
            # numbers in it, a model this narrow could never be sure of a token.
            initializer_range=0.2,
        )
    )
    model.to(torch.bfloat16).save_pretrained(folder)


if __name__ == "__main__":
    place, file, *numbers = sys.argv[1:]
    width, vocabulary, seed = [int(number) for number in numbers] or [64, 400, 0]
    build(
        Path(place),
        Path(file).read_text(encoding="utf-8").splitlines(),
        width=width,
        vocabulary=vocabulary,
        seed=seed,
    )

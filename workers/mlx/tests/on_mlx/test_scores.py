"""The loss in parts gives the same numbers as the loss of MLX-LM, which takes all scores at once,
for each way in which its models make scores. The models have random weights."""

from __future__ import annotations

import importlib
from typing import Any

import mlx.core as mx
import mlx.nn as nn
import pytest
from mlx.utils import tree_flatten, tree_map
from nx_engine.contracts.training import Adapter, AdapterType
from nx_mlx import scores
from nx_mlx.adapter import add_adapter, new_settings
from nx_mlx.scores import loss_of_answers, places_that_count
from nx_trainer.rows import IGNORED

WORDS = 50
SIZES: dict[str, Any] = {
    "hidden_size": 32,
    "intermediate_size": 64,
    "num_hidden_layers": 2,
    "num_attention_heads": 4,
    "num_key_value_heads": 2,
    "head_dim": 8,
    "vocab_size": WORDS,
    "rms_norm_eps": 1e-6,
    "rope_theta": 1e4,
    "max_position_embeddings": 64,
}
GEMMA = SIZES | {
    "query_pre_attn_scalar": 8,
    "attn_logit_softcapping": 50.0,
    "final_logit_softcapping": 30.0,
}
TYPES = {
    "llama": SIZES | {"tie_word_embeddings": True},
    "qwen3": SIZES | {"tie_word_embeddings": False},
    "gemma2": GEMMA,  # Limits its scores.
    # Two models in one, for text and pictures. Its layers follow a pattern of six.
    "gemma3": {
        "text_config": SIZES | {"model_type": "gemma3_text", "num_hidden_layers": 6},
        "vocab_size": WORDS,
    },
}


def make(kind: str, *, whole: bool) -> Any:
    module = importlib.import_module(f"mlx_lm.models.{kind}")
    model = module.Model(module.ModelArgs.from_dict(TYPES[kind] | {"model_type": kind}))
    mx.random.seed(3)
    model.update(tree_map(lambda value: mx.random.normal(value.shape) * 0.1, model.parameters()))
    if not whole:
        wanted = Adapter(type=AdapterType.LORA, rank=4, alpha=8)
        add_adapter(model, new_settings(model, wanted), AdapterType.LORA)
    model.train()
    return model


def plain(model: Any, ids: Any, labels: Any, share: float) -> Any:
    counts = labels[:, 1:] != IGNORED
    losses = nn.losses.cross_entropy(model(ids[:, :-1]), mx.where(counts, labels[:, 1:], 0))
    return (losses * counts).sum() * share


@pytest.mark.parametrize("whole", [False, True], ids=["adapter", "whole model"])
@pytest.mark.parametrize("kind", TYPES)
def test_the_loss_and_the_gradients_stay_the_same(
    kind: str, whole: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scores, "AT_ONCE", 8)
    model = make(kind, whole=whole)
    ids = mx.random.randint(0, WORDS, (3, 24))
    asked = [2, 15, 23]  # So many tokens of each row are the question.
    labels = [
        [IGNORED] * first + row[first:] for first, row in zip(asked, ids.tolist(), strict=True)
    ]
    places = places_that_count(labels)
    assert len(places) == 32
    arrays = (ids, mx.array(labels), 0.5)
    expected, wanted = nn.value_and_grad(model, plain)(model, *arrays)
    for chosen in (mx.array(places), None):
        loss, gradients = nn.value_and_grad(model, loss_of_answers)(model, *arrays, chosen)
        assert loss.item() == pytest.approx(expected.item(), rel=1e-5)
        found, before = dict(tree_flatten(gradients)), dict(tree_flatten(wanted))
        assert found.keys() == before.keys()
        for name, value in before.items():
            assert mx.allclose(found[name], value, rtol=1e-3, atol=1e-5).item(), name


def test_places_are_filled_up() -> None:
    places = places_that_count([[1, 2, IGNORED, 4], [IGNORED, IGNORED, 7, IGNORED]])
    assert places[:4] == [0, 2, 4, -1]
    assert len(places) == scores.AT_ONCE

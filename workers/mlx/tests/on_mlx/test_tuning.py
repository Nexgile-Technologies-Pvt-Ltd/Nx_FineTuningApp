"""DoRA, the whole model and plain text with MLX, with what only this worker has."""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
from pathlib import Path

import pytest
from nx_engine.contracts.training import (
    ComputeFormat,
    ExitCode,
    Method,
    Precision,
    StepEvent,
    WarningEvent,
)
from nx_trainer.rows import IGNORED, ChatEncoder
from nx_trainer.testing import of, sample_pairs, sample_ratings, sample_rows
from nx_trainer.testing.tuning import *  # noqa: F403
from nx_trainer.testing.tuning import (
    DORA,
    SETTINGS,
    WHOLE,
    MakeRun,
    Train,
    end_of,
    losses,
    result_of,
)


def test_a_whole_model_opens_with_mlx_lm(make_run: MakeRun, train: Train) -> None:
    import mlx.core as mx
    from mlx_lm.utils import load
    from nx_mlx.mlx_backend import loss_of_answers

    folder = make_run(
        settings=SETTINGS, adapter=WHOLE, precision=Precision(compute=ComputeFormat.BF16)
    )
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    assert any("fp32" in warning.message for warning in of(WarningEvent, events))
    result = result_of(folder)
    model, tokenizer = load(str(result))
    assert model.model.layers[0].self_attn.q_proj.weight.dtype == mx.bfloat16
    encoder = ChatEncoder(tokenizer._tokenizer)
    total = count = 0.0
    for row in sample_rows():
        ids, labels = encoder.encode(row["messages"], None)
        total += float(loss_of_answers(model, mx.array([ids]), mx.array([labels]), 1.0).item())
        count += sum(label != IGNORED for label in labels[1:])
    assert total / count == pytest.approx(min(losses(events)), rel=0.05)
    checkpoint = next(folder.checkpoints.rglob("model.safetensors")).parent
    size = (result / "model.safetensors").stat().st_size
    assert (checkpoint / "model.safetensors").stat().st_size > 1.9 * size
    assert (checkpoint / "tokenizer.json").is_file()


def test_dora_opens_with_mlx_lm(make_run: MakeRun, train: Train, mini: Path) -> None:
    from mlx_lm.utils import load

    folder = make_run(settings=SETTINGS, adapter=DORA)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    result = result_of(folder)
    config = json.loads((result / "adapter_config.json").read_text(encoding="utf-8"))
    assert config["fine_tune_type"] == "dora"
    model, _ = load(str(mini), adapter_path=str(result))
    assert type(model.model.layers[0].self_attn.q_proj).__name__ == "DoRALinear"


def test_what_mlx_does_not_have_needs_a_gpu_server(make_run: MakeRun, train: Train) -> None:
    for method, rows in (
        (Method.DPO, sample_pairs(8)),
        (Method.KTO, sample_ratings(8)),
        (Method.ORPO, sample_pairs(8)),
    ):
        stage = (method, rows, rows, {"beta": 0.1})
        _, events = train(make_run(name=method.value, stages=[stage]))
        end = end_of(events)
        assert end.code == "method_needs_gpu_server"
        assert method.short_name in end.message
        assert "GPU server" in (end.next_step or "")
        assert not of(StepEvent, events)

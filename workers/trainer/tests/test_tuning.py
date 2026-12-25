"""DoRA, the whole model and plain text with PyTorch, with what only this worker has."""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
from pathlib import Path

import pytest
from nx_engine.contracts.training import ExitCode
from nx_trainer.rows import IGNORED, ChatEncoder
from nx_trainer.testing import sample_rows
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


def test_a_whole_model_opens_like_any_other(make_run: MakeRun, train: Train, mini: Path) -> None:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    folder = make_run(settings=SETTINGS, adapter=WHOLE)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    result = result_of(folder)
    config = json.loads((result / "config.json").read_text(encoding="utf-8"))
    assert config["dtype"] == "bfloat16"
    assert str(mini) not in json.dumps(config), "no folder of this computer"
    model = AutoModelForCausalLM.from_pretrained(result, use_safetensors=True)
    assert model.dtype == torch.bfloat16
    tokenizer = AutoTokenizer.from_pretrained(result)
    assert tokenizer.chat_template
    # The weights in 16 bits give the loss that the run measured with 32.
    encoder = ChatEncoder(tokenizer)
    total = count = 0.0
    for row in sample_rows():
        ids, labels = encoder.encode(row["messages"], None)
        with torch.no_grad():
            loss = model(torch.tensor([ids]), labels=torch.tensor([labels])).loss
        size = sum(label != IGNORED for label in labels[1:])
        total, count = total + float(loss) * size, count + size
    assert total / count == pytest.approx(min(losses(events)), rel=0.05)
    # Each checkpoint is a whole model in 32 bits, with one file of weights.
    checkpoint = next(folder.checkpoints.rglob("model.safetensors")).parent
    size = (result / "model.safetensors").stat().st_size
    assert (checkpoint / "model.safetensors").stat().st_size > 1.9 * size
    assert (checkpoint / "tokenizer.json").is_file()


def test_dora_learns_how_large_each_weight_is(make_run: MakeRun, train: Train) -> None:
    from safetensors.torch import load_file

    folder = make_run(settings=SETTINGS, adapter=DORA)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    assert losses(events)
    weights = load_file(result_of(folder) / "adapter_model.safetensors")
    assert any("lora_magnitude_vector" in name for name in weights)
    config = json.loads((result_of(folder) / "adapter_config.json").read_text(encoding="utf-8"))
    assert config["use_dora"] is True

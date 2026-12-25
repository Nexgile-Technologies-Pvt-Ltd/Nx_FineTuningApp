"""A model and rows for the tests. Everything here is made up and proves only that the code works.

`mini` is built on the spot with random weights and a vocabulary of a few hundred tokens. It is
small enough to learn a handful of sentences by heart in seconds, and needs no network. The
tests that use it say nothing about the quality of any real model.
"""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    BaseModelRef,
    DatasetRef,
    Event,
    EventReader,
    Method,
    RowsFile,
    RunFolder,
    RunInputs,
    RunSpec,
    Settings,
    Stage,
    StageInputs,
    Target,
    TargetKind,
    dump_run_file,
    file_digest,
    write_atomic,
)
from nx_trainer.environment import SETTINGS

BASE = BaseModelRef(id="sample/mini", commit="0" * 40)

TEMPLATE = (
    "{% for message in messages %}"
    "{{ '<|im_start|>' + message['role'] + '\n' + message['content'] + '<|im_end|>' + '\n' }}"
    "{% endfor %}"
    "{% if add_generation_prompt %}{{ '<|im_start|>assistant\n' }}{% endif %}"
)

COLOURS = ["red", "blue", "green", "white", "black", "yellow", "brown", "grey"]


def chat(question: str, answer: str, row_id: str = "r") -> dict[str, Any]:
    return {
        "row_id": row_id,
        "messages": [
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
        ],
    }


def sample_rows(count: int = 16) -> list[dict[str, Any]]:
    """Which colour belongs to which made-up form. The answer needs the question."""
    return [
        chat(f"Sample form {i}: which colour?", f"The colour is {COLOURS[i % 8]}.", f"row-{i}")
        for i in range(count)
    ]


@pytest.fixture(scope="session")
def mini(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The folder of a random model with a chat template."""
    pytest.importorskip(
        "torch",
        reason="needs the environment of the worker: cd workers/trainer, uv run --extra cpu pytest",
    )
    os.environ.update(SETTINGS)  # the libraries read these when they are imported
    import torch
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers
    from transformers import PreTrainedTokenizerFast, Qwen2Config, Qwen2ForCausalLM

    folder = tmp_path_factory.mktemp("models") / "mini model ä"
    special = ["<|endoftext|>", "<|im_start|>", "<|im_end|>"]
    tokenizer = Tokenizer(models.BPE())
    tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tokenizer.decoder = decoders.ByteLevel()
    corpus = [message["content"] for row in sample_rows(64) for message in row["messages"]]
    tokenizer.train_from_iterator(
        corpus,
        trainers.BpeTrainer(
            vocab_size=400,
            special_tokens=special,
            initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
            show_progress=False,
        ),
    )
    fast = PreTrainedTokenizerFast(
        tokenizer_object=tokenizer,
        eos_token="<|im_end|>",
        pad_token="<|endoftext|>",
        chat_template=TEMPLATE,
    )
    fast.save_pretrained(folder)
    torch.manual_seed(0)
    model = Qwen2ForCausalLM(
        Qwen2Config(
            vocab_size=len(fast),
            hidden_size=64,
            intermediate_size=128,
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
    return folder


@pytest.fixture
def tokenizer(mini: Path) -> Any:
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(mini)


def _write(folder: RunFolder, name: str, rows: Sequence[dict[str, Any]]) -> RowsFile:
    path = folder.data / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as file:
        file.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    return RowsFile(path=f"data/{name}", sha256=file_digest(path), rows=len(rows))


@pytest.fixture
def make_run(tmp_path: Path) -> Callable[..., RunFolder]:
    """Prepares a run folder as the engine does. Each stage is (method, rows, validation rows,
    settings)."""

    def make(
        rows: Sequence[dict[str, Any]] | None = None,
        validation: Sequence[dict[str, Any]] | None = None,
        *,
        name: str = "run 1 ä",
        settings: dict[str, Any] | None = None,
        stages: Sequence[tuple[Method, Any, Any, dict[str, Any]]] | None = None,
        inputs: dict[str, Any] | None = None,
        **spec: Any,
    ) -> RunFolder:
        folder = RunFolder(tmp_path / name)
        rows = sample_rows() if rows is None else rows
        validation = rows if validation is None else validation
        plan = stages or [(Method.SFT, rows, validation, settings or {})]
        defaults: dict[str, Any] = {
            "epochs": 3,
            "learning_rate": 0.01,
            "batch_size": 4,
            "gradient_accumulation": 1,
            "max_length": 64,
        }
        made = RunSpec(
            **{
                "name": "Sample",
                "base_model": BASE,
                "target": Target(kind=TargetKind.LOCAL_CPU),
                "stages": tuple(
                    Stage(
                        method=method,
                        dataset=DatasetRef(version_id=f"sample-{i}", digest="0" * 64),
                        settings=Settings(**(defaults | chosen)),
                    )
                    for i, (method, _, _, chosen) in enumerate(plan)
                ),
            }
            | spec
        )
        files = tuple(
            StageInputs(
                train=_write(folder, f"stage-{i}/train.jsonl", train),
                validation=_write(folder, f"stage-{i}/validation.jsonl", check) if check else None,
            )
            for i, (_, train, check, _) in enumerate(plan)
        )
        write_atomic(folder.run_file, dump_run_file(made))
        prepared = RunInputs(
            **{
                "run_id": folder.path.name,
                "run_file_digest": made.digest,
                "stages": files,
                "code_version": "test",
                "sample": True,
            }
            | (inputs or {})
        )
        write_atomic(folder.inputs, prepared.model_dump_json(by_alias=True))
        return folder

    return make


@pytest.fixture
def train(mini: Path) -> Callable[..., tuple[int, list[Event]]]:
    """Runs the worker in this process, and gives its exit code and all events so far."""
    from nx_trainer.session import run_worker
    from nx_trainer.torch_backend import TorchBackend

    def run(folder: RunFolder, model: Path | None = None) -> tuple[int, list[Event]]:
        code = run_worker(folder.path, model or mini, TorchBackend)
        return code, EventReader(folder.events).read()

    return run


def of[T](kind: type[T], events: Sequence[Event]) -> list[T]:
    return [event for event in events if isinstance(event, kind)]

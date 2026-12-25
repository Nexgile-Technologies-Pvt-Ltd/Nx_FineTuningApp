"""Made-up rows, a small tokenizer and a run folder, for the tests of both workers.

They prove only that the code works, and say nothing about the quality of any real model.
"""

# The training libraries live only in the environment of a worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nx_engine.contracts.training import (
    BaseModelRef,
    DatasetRef,
    Event,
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
    Teacher,
    Validation,
    dump_run_file,
    file_digest,
    write_atomic,
)

BASE = BaseModelRef(id="sample/mini", commit="0" * 40)

COLOURS = ["red", "blue", "green", "white", "black", "yellow", "brown", "grey"]

TEMPLATE = (
    "{% for message in messages %}"
    "{{ '<|im_start|>' + message['role'] + '\n' + message['content'] + '<|im_end|>' + '\n' }}"
    "{% endfor %}"
    "{% if add_generation_prompt %}{{ '<|im_start|>assistant\n' }}{% endif %}"
)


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


def sample_pairs(count: int = 16) -> list[dict[str, Any]]:
    """The same made-up forms. The better answer names the colour, and the worse one another."""
    return [
        {
            "row_id": f"pair-{i}",
            "prompt": [{"role": "user", "content": f"Sample form {i}: which colour?"}],
            "chosen": [{"role": "assistant", "content": f"The colour is {COLOURS[i % 8]}."}],
            "rejected": [
                {"role": "assistant", "content": f"The colour is {COLOURS[(i + 3) % 8]}."}
            ],
        }
        for i in range(count)
    ]


def sample_ratings(count: int = 16, bad: int | None = None) -> list[dict[str, Any]]:
    """The same made-up forms, each with one answer that is good or bad. The last `bad` ones are
    bad. Without it, every second one is."""
    out = []
    for i in range(count):
        good = i % 2 == 0 if bad is None else i < count - bad
        colour = COLOURS[(i if good else i + 3) % 8]
        out.append(
            {
                "row_id": f"rated-{i}",
                "prompt": [{"role": "user", "content": f"Sample form {i}: which colour?"}],
                "answer": [{"role": "assistant", "content": f"The colour is {colour}."}],
                "good": good,
            }
        )
    return out


def sample_questions(count: int = 16) -> list[dict[str, Any]]:
    """The same made-up forms without an answer."""
    return [
        {
            "row_id": f"question-{i}",
            "prompt": [{"role": "user", "content": f"Sample form {i}: which colour?"}],
        }
        for i in range(count)
    ]


def sample_plain(count: int = 16) -> list[dict[str, Any]]:
    """Made-up plain text without a question."""
    return [
        {"row_id": f"text-{i}", "text": f"Sample form {i} is {COLOURS[i % 8]}. Nobody uses it."}
        for i in range(count)
    ]


def sample_texts() -> list[str]:
    return [message["content"] for row in sample_rows(64) for message in row["messages"]]


def of[T](kind: type[T], events: Sequence[Event]) -> list[T]:
    return [event for event in events if isinstance(event, kind)]


def make_tokenizer(texts: Sequence[str], vocabulary: int = 400) -> Any:
    """Learns its words from `texts`, and has a chat template."""
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers
    from transformers import PreTrainedTokenizerFast

    tokenizer = Tokenizer(models.BPE())
    tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tokenizer.decoder = decoders.ByteLevel()
    tokenizer.train_from_iterator(
        texts,
        trainers.BpeTrainer(
            vocab_size=vocabulary,
            special_tokens=["<|endoftext|>", "<|im_start|>", "<|im_end|>"],
            initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
            show_progress=False,
        ),
    )
    return PreTrainedTokenizerFast(
        tokenizer_object=tokenizer,
        eos_token="<|im_end|>",
        pad_token="<|endoftext|>",
        chat_template=TEMPLATE,
    )


def _write(folder: RunFolder, name: str, rows: Sequence[dict[str, Any]]) -> RowsFile:
    path = folder.data / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as file:
        file.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    return RowsFile(path=f"data/{name}", sha256=file_digest(path), rows=len(rows))


def make_run_folder(
    place: Path,
    rows: Sequence[dict[str, Any]] | None = None,
    validation: Sequence[dict[str, Any]] | None = None,
    *,
    name: str = "run 1 ä",
    settings: dict[str, Any] | None = None,
    checks: dict[str, Any] | None = None,
    stages: Sequence[tuple[Method, Any, Any, dict[str, Any]]] | None = None,
    inputs: dict[str, Any] | None = None,
    teacher: Teacher | None = None,
    **spec: Any,
) -> RunFolder:
    """Prepares a run folder as the engine does. Each stage is (method, rows, validation rows,
    settings). `checks` is the part `validation` of the run file. `teacher` is for the stages of
    on-policy distillation. A test puts the files of its adapter into the folder `teacher`."""
    folder = RunFolder(place / name)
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
            "validation": Validation(**(checks or {})),
            "stages": tuple(
                Stage(
                    method=method,
                    dataset=DatasetRef(version_id=f"sample-{i}", digest="0" * 64),
                    settings=Settings(**(defaults | chosen)),
                    teacher=teacher if method is Method.DISTIL_ON_POLICY else None,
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
            teacher_adapter="teacher" if stage.teacher and stage.teacher.adapter else None,
        )
        for i, ((_, train, check, _), stage) in enumerate(zip(plan, made.stages, strict=True))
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

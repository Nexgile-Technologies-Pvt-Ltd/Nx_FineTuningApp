"""Which tokens count in the loss, and what happens to rows that do not fit."""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import RowsFile, file_digest
from nx_trainer.failures import WorkerFailure
from nx_trainer.rows import (
    IGNORED,
    CannotEncode,
    ChatEncoder,
    RowReport,
    encode_chat_rows,
    encode_preference_rows,
    padding_token,
    read_rows,
)
from nx_trainer.testing import chat


def templates_of_trl() -> Path:
    trl = find_spec("trl")
    assert trl is not None and trl.origin is not None
    return Path(trl.origin).parent / "chat_templates"


# The template of the small tokenizer, with marks around the answers.
MARKED = (
    "{% for message in messages %}{{ '<|im_start|>' + message['role'] + '\n' }}"
    "{% if message['role'] == 'assistant' %}"
    "{% generation %}{{ message['content'] + '<|im_end|>' }}{% endgeneration %}"
    "{% else %}{{ message['content'] + '<|im_end|>' }}{% endif %}{{ '\n' }}{% endfor %}"
)


def counted(tokenizer: Any, labels: list[int]) -> list[str]:
    """The text of each stretch of tokens that counts."""
    parts: list[list[int]] = [[]]
    for label in labels:
        if label == IGNORED:
            if parts[-1]:
                parts.append([])
        else:
            parts[-1].append(label)
    return [tokenizer.decode(part) for part in parts if part]


def test_only_the_answer_and_its_end_token_count(tokenizer: Any) -> None:
    row = chat("Sample question?", "Sample answer.")
    ids, labels = ChatEncoder(tokenizer).encode(row["messages"], None)
    assert counted(tokenizer, labels) == ["Sample answer.<|im_end|>"]
    assert [i for i, label in zip(ids, labels, strict=True) if label != IGNORED] == [
        label for label in labels if label != IGNORED
    ]
    # The rest of the conversation is there, but does not count.
    assert "Sample question?" in tokenizer.decode(ids)


def test_every_answer_of_a_conversation_counts(tokenizer: Any) -> None:
    messages = [
        {"role": "system", "content": "Be short."},
        {"role": "user", "content": "One?"},
        {"role": "assistant", "content": "First."},
        {"role": "user", "content": "Two?"},
        {"role": "assistant", "content": "Second."},
    ]
    _, labels = ChatEncoder(tokenizer).encode(messages, None)
    assert counted(tokenizer, labels) == ["First.<|im_end|>", "Second.<|im_end|>"]


@pytest.mark.parametrize("marked", [False, True])
def test_an_answer_that_is_only_context_never_counts(tokenizer: Any, marked: bool) -> None:
    """OpenAI's files say this with `"weight": 0`."""
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "One?"},
        {"role": "assistant", "content": "First.", "learn": False},
        {"role": "user", "content": "Two?"},
        {"role": "assistant", "content": "Second."},
    ]
    template = MARKED if marked else None
    ids, labels = ChatEncoder(tokenizer, template).encode(messages, None)
    assert counted(tokenizer, labels) == ["Second.<|im_end|>"]
    assert "First." in tokenizer.decode(ids), "it is still there to read"
    messages[1].pop("learn")
    same, both = ChatEncoder(tokenizer, template).encode(messages, None)
    assert same == ids
    assert counted(tokenizer, both) == ["First.<|im_end|>", "Second.<|im_end|>"]
    only = [{**message, "learn": False} for message in messages]
    with pytest.raises(CannotEncode):
        ChatEncoder(tokenizer, template).encode(only, None)


def test_an_answer_that_repeats_the_question_is_not_confused_with_it(tokenizer: Any) -> None:
    row = chat("Say hello", "Say hello")
    _, labels = ChatEncoder(tokenizer).encode(row["messages"], None)
    assert counted(tokenizer, labels) == ["Say hello<|im_end|>"]


CONVERSATION = [
    {"role": "user", "content": "One?"},
    {"role": "assistant", "content": "First answer."},
    {"role": "user", "content": "Two?"},
    {"role": "assistant", "content": "Second answer."},
]


@pytest.mark.parametrize(
    "name",
    [
        "qwen2_5",
        "qwen3",
        "qwen3_8",
        "llama3",
        "gemma3",
        "gemma4",
        "phi4",
        "gptoss",
        "mistral_v3",
        "nemotron_3_5_lightning",
    ],
)
def test_real_templates(tokenizer: Any, name: str) -> None:
    """The templates that TRL ships are copies of the ones in real models."""
    templates = templates_of_trl()
    path = templates / f"{name}.jinja"
    tokenizer.bos_token = "<|endoftext|>"
    tokenizer.chat_template = path.read_text(encoding="utf-8")
    marked_path = templates / f"{name}_training.jinja"
    marked = marked_path.read_text(encoding="utf-8") if marked_path.exists() else None
    for template in (marked, None):
        ids, labels = ChatEncoder(tokenizer, template).encode(CONVERSATION, None)
        assert ids == tokenizer.apply_chat_template(CONVERSATION, tokenize=True)["input_ids"]
        text = " ".join(counted(tokenizer, labels))
        assert "Second answer." in text
        assert "One?" not in text
        assert "Two?" not in text


def test_a_marked_template_with_other_tokens_is_not_used(tokenizer: Any) -> None:
    other = "{% for m in messages %}{% generation %}X{{ m.content }}{% endgeneration %}{% endfor %}"
    row = chat("Sample question?", "Sample answer.")
    with_other = ChatEncoder(tokenizer, other).encode(row["messages"], None)
    assert with_other == ChatEncoder(tokenizer).encode(row["messages"], None)


def test_tool_calls_are_written_once_as_json(tokenizer: Any) -> None:
    tokenizer.chat_template = (templates_of_trl() / "qwen2_5.jinja").read_text(encoding="utf-8")
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Weather in Köln?"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "1",
                    "type": "function",
                    "function": {"name": "weather", "arguments": '{"city": "Köln"}'},
                }
            ],
        },
        {"role": "tool", "content": "9 degrees", "tool_call_id": "1"},
        {"role": "assistant", "content": "It is 9 degrees."},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "weather",
                "description": "Sample tool",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
        }
    ]
    _, labels = ChatEncoder(tokenizer).encode(messages, tools)
    call, answer = counted(tokenizer, labels)
    inside = call.split("<tool_call>")[1].split("</tool_call>")[0]
    assert json.loads(inside) == {"name": "weather", "arguments": {"city": "Köln"}}
    assert answer.startswith("It is 9 degrees.")
    assert "9 degrees<" not in call


def encode(tokenizer: Any, rows: list[dict[str, Any]], max_length: int) -> tuple[Any, RowReport]:
    report = RowReport()
    return encode_chat_rows(iter(rows), ChatEncoder(tokenizer), max_length, report), report


def test_long_rows_are_cut_and_counted(tokenizer: Any) -> None:
    rows = [chat("Short?", "Yes.", "a"), chat("Short?", "A longer answer. " * 20, "b")]
    out, report = encode(tokenizer, rows, 40)
    assert [len(row.input_ids) for row in out] == [len(out[0].input_ids), 40]
    assert report.cut_rows == 1
    assert report.longest_tokens > 40
    assert report.answer_tokens == sum(row.answer_tokens for row in out)


def test_a_row_with_nothing_left_to_learn_is_reported(tokenizer: Any) -> None:
    rows = [
        chat("Far too long? " * 30, "Lost.", "long question"),
        {"row_id": "no answer", "messages": [{"role": "user", "content": "Hello?"}]},
        chat("Fine?", "Yes.", "good"),
    ]
    out, report = encode(tokenizer, rows, 40)
    assert [row.row_id for row in out] == ["good"]
    assert report.dropped_rows == 2
    reasons = {row.row_id: row.reason for row in report.dropped}
    assert "longer than 40 tokens" in reasons["long question"]
    assert "no answer" in reasons["no answer"]


def test_a_conversation_that_the_template_refuses_is_reported(tokenizer: Any) -> None:
    tokenizer.chat_template = (
        "{% if messages[0].role == 'system' %}{{ raise_exception('No system role') }}{% endif %}"
        + tokenizer.chat_template
    )
    rows = [
        {
            "row_id": "s",
            "messages": [
                {"role": "system", "content": "x"},
                {"role": "user", "content": "y"},
                {"role": "assistant", "content": "z"},
            ],
        }
    ]
    out, report = encode(tokenizer, rows, 40)
    assert out == []
    assert "No system role" in report.dropped[0].reason


def test_no_more_than_fifty_dropped_rows_are_listed(tokenizer: Any) -> None:
    rows = [{"row_id": str(i), "messages": []} for i in range(60)]
    _, report = encode(tokenizer, rows, 40)
    assert report.dropped_rows == 60
    assert len(report.dropped) == 50


def test_a_model_without_a_chat_template_is_refused(tokenizer: Any) -> None:
    tokenizer.chat_template = None
    with pytest.raises(WorkerFailure) as caught:
        ChatEncoder(tokenizer)
    assert caught.value.code == "no_chat_template"
    assert caught.value.next_step


def test_padding_never_counts_even_when_it_is_the_end_token(tokenizer: Any) -> None:
    from trl.trainer.sft_trainer import DataCollatorForLanguageModeling

    tokenizer.pad_token = None
    pad = padding_token(tokenizer)
    assert pad == tokenizer.eos_token_id
    out, _ = encode(tokenizer, [chat("A?", "Yes."), chat("A longer one?", "No, not at all.")], 60)
    batch = DataCollatorForLanguageModeling(pad_token_id=pad)(
        [{"input_ids": row.input_ids, "labels": row.labels} for row in out]
    )
    padding = batch["attention_mask"] == 0
    assert padding.any()
    assert (batch["labels"][padding] == IGNORED).all()
    # The end token of each answer still counts, so the model learns to stop.
    assert ((batch["labels"] == pad).sum(dim=1) == 1).all()


def test_rows_that_changed_on_the_way_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "train.jsonl"
    path.write_text(json.dumps(chat("a", "b")) + "\n")
    file = RowsFile(path="train.jsonl", sha256=file_digest(path), rows=1)
    assert len(list(read_rows(tmp_path, file))) == 1
    path.write_text(json.dumps(chat("a", "c")) + "\n")
    with pytest.raises(WorkerFailure, match="changed"):
        list(read_rows(tmp_path, file))
    path.unlink()
    with pytest.raises(WorkerFailure, match="missing"):
        list(read_rows(tmp_path, file))


def pair(prompt: Any, chosen: str, rejected: str, row_id: str = "p") -> dict[str, Any]:
    if isinstance(prompt, str):
        prompt = [{"role": "user", "content": prompt}]
    return {
        "row_id": row_id,
        "prompt": prompt,
        "chosen": [{"role": "assistant", "content": chosen}],
        "rejected": [{"role": "assistant", "content": rejected}],
    }


def test_both_answers_follow_the_same_prompt(tokenizer: Any) -> None:
    report = RowReport()
    long_prompt = CONVERSATION[:3]
    rows = [pair("Which one?", "The good one.", "The bad one."), pair(long_prompt, "Yes.", "No.")]
    out = encode_preference_rows(iter(rows), ChatEncoder(tokenizer), 100, report)
    first, second = out
    assert tokenizer.decode(first.prompt_ids).endswith(
        "Which one?<|im_end|>\n<|im_start|>assistant\n"
    )
    assert tokenizer.decode(first.rejected_ids) == "The bad one.<|im_end|>\n"
    assert tokenizer.decode(first.prompt_ids + first.chosen_ids).count("The good one.") == 1
    assert tokenizer.decode(second.chosen_ids).startswith("Yes.<|im_end|>")
    assert "First answer." in tokenizer.decode(second.prompt_ids)


def test_pairs_that_cannot_teach_are_dropped(tokenizer: Any) -> None:
    report = RowReport()
    rows = [
        pair("Which one?", "Same.", "Same.", "same"),
        pair("Far too long? " * 30, "Yes.", "No.", "long"),
        pair("Fine?", "Yes.", "No.", "good"),
    ]
    out = encode_preference_rows(iter(rows), ChatEncoder(tokenizer), 40, report)
    assert [row.row_id for row in out] == ["good"]
    assert {row.row_id for row in report.dropped} == {"same", "long"}

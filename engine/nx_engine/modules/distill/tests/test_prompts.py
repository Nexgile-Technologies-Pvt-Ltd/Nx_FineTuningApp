"""Prompts from a file, a dataset or passages, and which of them the teacher answers."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nx_engine.contracts.datasets import DatasetRow, Message
from nx_engine.fakes.curation import make_chunk
from nx_engine.fakes.datasets import CHAT_VERSION_ID, FakeDatasets

from .. import prompts
from ..prompts import (
    Found,
    Prompt,
    PromptsError,
    WhyLeftOut,
    choose,
    digest_of,
    from_file,
    from_passage,
    from_row,
    without_repeats,
)


def texts(found: Found) -> list[str]:
    return [prompt.messages[-1].content for prompt in found.prompts]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.txt", "First?\n\n  Second?  \r\n"),
        ("a.jsonl", '{"prompt": "First?"}\n{"question": "Second?"}\n'),
        ("a.json", '["First?", {"input": "Second?"}]'),
        ("a.csv", 'Prompt,Category\n"First?",A\nSecond?,\n'),
        ("a.csv", "category;prompt\nA;First?\n;Second?\n"),
        ("a.tsv", "prompt\tcategory\nFirst?\tA\nSecond?\t\n"),
        ("A.TXT", "\ufeffFirst?\nSecond?"),
    ],
)
def test_every_kind_of_file_gives_the_same_prompts(name: str, content: str) -> None:
    found = from_file(name, content.encode())
    assert texts(found) == ["First?", "Second?"]
    assert not found.left_out


def test_a_conversation_ends_with_the_question() -> None:
    """The answer in the file is left away, because the teacher writes its own."""
    line = (
        '{"category": "Motor", "messages": [{"role": "system", "content": "Be brief."},'
        '{"role": "user", "content": "One?"}, {"role": "assistant", "content": "1"},'
        '{"role": "user", "content": "Two?"}, {"role": "assistant", "content": "2"}]}'
    )
    (prompt,) = from_file("a.jsonl", line.encode()).prompts
    assert [m.content for m in prompt.messages] == ["Be brief.", "One?", "1", "Two?"]
    assert prompt.category == "Motor"


def test_a_line_that_cannot_be_read_is_named_without_its_text() -> None:
    content = '{"prompt": "Good?"}\n{"prompt": \n{"other": "secret text"}\n{"prompt": " "}\n17\n'
    found = from_file("a.jsonl", content.encode())
    assert texts(found) == ["Good?"]
    assert found.left_out == {WhyLeftOut.NOT_READABLE: 4}
    assert [problem.split(":")[0] for problem in found.problems] == [
        "Line 2",
        "Line 3",
        "Line 4",
        "Line 5",
    ]
    assert "secret" not in " ".join(found.problems)


def test_only_the_first_problems_are_named_and_all_are_counted() -> None:
    found = from_file("a.jsonl", b"{\n" * 100)
    assert found.left_out[WhyLeftOut.NOT_READABLE] == 100
    assert len(found.problems) == prompts.MAX_PROBLEMS


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("a.xlsx", b"PK", "distill.file_type"),
        ("prompts", b"First?", "distill.file_type"),
        ("a.txt", "Grüße?".encode("latin-1"), "distill.file_not_utf8"),
        ("a.json", b'{"prompt": "One?"}', "distill.file_not_valid"),
        ("a.csv", b"name,age\nA,3\n", "distill.file_without_prompts"),
        ("a.csv", b"", "distill.file_without_prompts"),
    ],
)
def test_a_file_that_cannot_be_used_says_what_to_do(name: str, content: bytes, code: str) -> None:
    with pytest.raises(PromptsError) as error:
        from_file(name, content)
    assert error.value.code == code
    assert error.value.next_step


def test_too_many_prompts_and_too_large_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prompts, "MAX_PROMPTS", 2)
    with pytest.raises(PromptsError) as error:
        from_file("a.txt", b"1\n2\n3\n")
    assert error.value.code == "distill.too_many_prompts"
    monkeypatch.setattr(prompts, "MAX_FILE_BYTES", 3)
    with pytest.raises(PromptsError) as error:
        from_file("a.txt", b"1\n2\n3\n")
    assert error.value.code == "distill.file_too_large"


def test_a_repeat_is_the_same_question_in_another_spelling() -> None:
    content = "What is a claim?\nwhat  is a CLAIM\nWhat is a - b?\nWhat is a b?\n"
    kept, repeated = without_repeats(from_file("a.txt", content.encode()).prompts)
    assert repeated == 1
    assert [p.messages[0].content for p in kept] == [
        "What is a claim?",
        "What is a - b?",
        "What is a b?",
    ]


def test_the_digest_covers_every_text_and_no_id() -> None:
    first = from_file("a.txt", b"One?\nTwo?").prompts
    again = from_file("b.jsonl", b'{"prompt": "One?"}\n{"prompt": "Two?"}').prompts
    assert digest_of(first) == digest_of(again)
    assert digest_of(first) != digest_of(first[:1])
    assert digest_of(first) != digest_of(from_file("a.txt", b"one?\nTwo?").prompts)


def test_a_larger_sample_contains_the_smaller_one() -> None:
    digests = [prompt.digest for prompt in from_file("a.txt", _lines(500)).prompts]
    small, large = choose(digests, 50, 42), choose(digests, 200, 42)
    assert (len(small), len(large)) == (50, 200)
    assert set(small) < set(large)
    assert small == sorted(small) == choose(digests, 50, 42)
    assert small != choose(digests, 50, 43)
    assert choose(digests, 900, 42) == list(range(500))


def _lines(count: int) -> bytes:
    return "\n".join(f"Sample question {number}?" for number in range(count)).encode()


def test_a_dataset_row_gives_its_question_and_its_sources() -> None:
    row = next(iter(FakeDatasets().iter_rows(CHAT_VERSION_ID)))
    prompt = from_row(row)
    assert isinstance(prompt, Prompt)
    assert [m.role for m in prompt.messages] == ["user"]
    assert prompt.citations == row.citations
    assert prompt.category == row.category


def test_a_row_with_tools_or_without_a_question_is_left_out() -> None:
    def row(*messages: Message) -> DatasetRow:
        base = next(iter(FakeDatasets().iter_rows(CHAT_VERSION_ID)))
        return replace(base, messages=messages)

    tool = row(Message(role="user", content="?"), Message(role="tool", content="1"))
    assert from_row(tool) is WhyLeftOut.USES_TOOLS
    assert from_row(row(Message(role="assistant", content="1"))) is WhyLeftOut.NOT_READABLE


def test_the_passage_goes_to_its_mark_or_below() -> None:
    chunk = make_chunk("Claims take 5 days.", category_name="Motor")
    citation = next(iter(FakeDatasets().iter_rows(CHAT_VERSION_ID))).citations[0]
    marked = from_passage(chunk, "Sum up “{passage}” in {n} words.", citation)
    assert marked.messages[0].content == "Sum up “Claims take 5 days.” in {n} words."
    below = from_passage(chunk, "Sum this up.", citation)
    assert below.messages[0].content == "Sum this up.\n\nClaims take 5 days."
    assert (below.category, below.citations) == ("Motor", (citation,))

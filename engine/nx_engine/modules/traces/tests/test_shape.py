"""One shape for messages, and no text that the clean-up does not see."""

from __future__ import annotations

import json
from typing import Any

import pytest

from nx_engine.contracts.traces import PartKind, TraceMessage
from nx_engine.modules.traces.shape import (
    NotReadableError,
    Said,
    from_openai,
    from_row,
    texts_of,
    to_row,
    with_texts,
)

EVERYTHING: dict[str, Any] = {
    "messages": [
        {"role": "developer", "content": "secret-1"},
        {
            "role": "user",
            "name": "not kept",
            "content": [
                {"type": "text", "text": "secret-2"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,secret"}},
                {"type": "input_audio", "input_audio": {"data": "secret", "format": "wav"}},
                {"type": "file", "file": {"file_data": "secret", "filename": "secret.pdf"}},
                {"type": "something new", "secret": "secret"},
            ],
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "secret-3",
                    "type": "function",
                    "function": {
                        "name": "secret-4",
                        "arguments": json.dumps(
                            {"secret-5": ["secret-6", 491701234567, {"deep": "secret-7"}], "n": 1}
                        ),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "secret-3", "content": '{"name": "secret-8"}'},
        {"role": "tool", "tool_call_id": "x", "content": "plain secret-9"},
        {"role": "assistant", "function_call": {"name": "old", "arguments": "{broken secret-10"}},
    ],
    "tools": [{"type": "function", "function": {"name": "a", "description": "secret-11"}}],
}
ANSWER = {"role": "assistant", "content": "secret-12", "refusal": "secret-13"}


def test_every_text_goes_to_the_clean_up_and_comes_back() -> None:
    said = from_openai(EVERYTHING, ANSWER)
    texts = texts_of(said)
    for number in range(1, 14):
        assert any(f"secret-{number}" in text for text in texts), number
    assert any("491701234567" in text for text in texts), "numbers are looked at as well"
    cleaned = with_texts(said, ["gone"] * len(texts))
    assert "secret" not in repr(cleaned)
    assert "491701234567" not in repr(cleaned)
    assert with_texts(said, texts) == said


def test_what_is_no_text_keeps_its_place_only() -> None:
    said = from_openai(EVERYTHING, ANSWER)
    kinds = [part.kind for part in said.messages[1].parts]
    assert kinds == [
        PartKind.TEXT,
        PartKind.IMAGE,
        PartKind.AUDIO,
        PartKind.FILE,
        PartKind.OTHER,
    ]
    assert "base64" not in repr(said)
    assert "secret.pdf" not in repr(said)


def test_tools_keep_their_structure() -> None:
    said = from_openai(EVERYTHING, ANSWER)
    [call] = said.messages[2].parts
    assert (call.kind, call.name, call.call_id) == (PartKind.TOOL_CALL, "secret-4", "secret-3")
    [result] = said.messages[3].parts
    assert (result.kind, result.call_id) == (PartKind.TOOL_RESULT, "secret-3")
    assert said.messages[5].parts[0].kind is PartKind.TOOL_CALL


def test_the_name_of_a_field_helps_the_clean_up() -> None:
    call = {"id": "1", "function": {"name": "f", "arguments": '{"phone": 4917012345678}'}}
    said = from_openai({"messages": [{"role": "assistant", "tool_calls": [call]}]}, None)
    texts = texts_of(said)
    assert "phone: 4917012345678" in texts
    changed = with_texts(said, [text.replace("4917012345678", "[PHONE]") for text in texts])
    assert changed.messages[0].parts[0].text == '{"phone": "[PHONE]"}'


def test_the_database_gives_the_same_back() -> None:
    said = from_openai(EVERYTHING, ANSWER)
    for message in said.messages:
        assert from_row(json.loads(json.dumps(to_row(message)))) == message


@pytest.mark.parametrize(
    "request_body",
    [
        {},
        {"messages": []},
        {"messages": [7]},
        {"messages": [{"role": "stranger", "content": "secret"}]},
        {"messages": [{"role": "user", "content": [7]}]},
    ],
)
def test_what_is_not_readable_is_never_quoted(request_body: dict[str, Any]) -> None:
    with pytest.raises(NotReadableError) as problem:
        from_openai(request_body, None)
    assert "secret" not in str(problem.value)


def test_very_deep_data_do_not_end_the_program() -> None:
    deep: Any = "x"
    for _ in range(200):
        deep = [deep]
    call = {"id": "1", "function": {"name": "f", "arguments": json.dumps(deep)}}
    said = from_openai({"messages": [{"role": "assistant", "tool_calls": [call]}]}, None)
    with pytest.raises(NotReadableError):
        texts_of(said)
    unreadable = "[" * 100_000
    call["function"] = {"name": "f", "arguments": unreadable}
    said = from_openai({"messages": [{"role": "assistant", "tool_calls": [call]}]}, None)
    assert unreadable in texts_of(said)


def test_too_many_texts_are_a_mistake() -> None:
    said = Said((TraceMessage(role="user", parts=()),))
    with pytest.raises(ValueError, match="more texts"):
        with_texts(said, ["one"])

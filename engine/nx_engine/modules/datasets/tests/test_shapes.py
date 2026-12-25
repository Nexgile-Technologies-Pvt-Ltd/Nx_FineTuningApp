"""Each of the usual formats, with the oddities that files have."""

from __future__ import annotations

import json
from typing import Any

import pytest
from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, Split, ToolCall
from nx_engine.modules.datasets.shapes import (
    ColumnMap,
    Reading,
    RoleName,
    Shape,
    ShapeSettings,
    read,
)

PLAIN = ShapeSettings()
# Made-up examples in the forms that these pages describe: see docs/decisions/E11.9.md
WEATHER = {
    "type": "function",
    "function": {"name": "get_weather", "parameters": {"type": "object", "properties": {}}},
}


def user(text: str) -> Message:
    return Message(role="user", content=text)


def said(text: str) -> Message:
    return Message(role="assistant", content=text)


def system(text: str) -> Message:
    return Message(role="system", content=text)


def row(value: dict[str, Any], settings: ShapeSettings = PLAIN) -> NewRow:
    found = read(value, settings)
    assert found.row is not None, found.problem
    return found.row


def test_an_openai_chat_with_a_system_message_and_calls_of_tools() -> None:
    call = {
        "id": "call_abc",
        "type": "function",
        "function": {"name": "get_weather", "arguments": '{"city": "Köln"}'},
    }
    value = {
        "messages": [
            {"role": "system", "content": "Be short."},
            {"role": "user", "content": "How is the weather?"},
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "call_abc", "content": "Rain"},
            {"role": "assistant", "content": "It rains.", "weight": 1},
        ],
        "tools": [WEATHER],
        "parallel_tool_calls": False,
    }
    found = read(value, PLAIN)
    assert found.row is not None
    assert found.shape is Shape.CHAT
    assert found.row.messages == (
        system("Be short."),
        user("How is the weather?"),
        Message(
            role="assistant",
            content=None,
            tool_calls=(ToolCall(id="call_abc", name="get_weather", arguments='{"city": "Köln"}'),),
        ),
        Message(role="tool", content="Rain", tool_call_id="call_abc"),
        said("It rains."),
    )
    assert json.loads(found.row.tools or "") == [WEATHER]
    assert (found.row.origin, found.row.kind) == (RowOrigin.IMPORT, RowKind.CHAT)
    assert found.ignored == ("parallel_tool_calls",)


def test_an_answer_with_the_weight_0_is_only_context() -> None:
    messages = [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello", "weight": 0},
        {"role": "user", "content": "Again"},
        {"role": "assistant", "content": "Hello again", "weight": 1},
    ]
    assert [m.learn for m in row({"messages": messages}).messages] == [True, False, True, True]
    nothing = read({"messages": messages[:2]}, PLAIN)
    assert nothing.problem == "The model would learn from none of its answers."


def test_the_older_form_of_calls() -> None:
    value = {
        "messages": [
            {"role": "user", "content": "How is the weather?"},
            {
                "role": "assistant",
                "content": None,
                "function_call": {"name": "get_weather", "arguments": "{}"},
            },
            {"role": "function", "name": "get_weather", "content": "Rain"},
            {"role": "assistant", "content": "It rains."},
        ],
        "functions": [WEATHER["function"]],
    }
    found = row(value)
    assert found.messages[1].tool_calls == (
        ToolCall(id="call_1", name="get_weather", arguments="{}"),
    )
    assert found.messages[2] == Message(
        role="tool", content="Rain", name="get_weather", tool_call_id="call_1"
    )
    assert json.loads(found.tools or "") == [WEATHER]


def test_an_openai_preference_file() -> None:
    value = {
        "input": {"messages": [{"role": "user", "content": "Hi"}], "tools": []},
        "preferred_output": [{"role": "assistant", "content": "Hello!"}],
        "non_preferred_output": [{"role": "assistant", "content": "What?"}],
    }
    found = row(value)
    assert found.kind is RowKind.PREFERENCE
    assert (found.messages, found.chosen, found.rejected) == (
        (user("Hi"),),
        (said("Hello!"),),
        (said("What?"),),
    )


CHOSEN = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello!"}]
REJECTED = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "What?"}]


@pytest.mark.parametrize(
    "value",
    [
        {"prompt": "Hi", "chosen": " Hello!", "rejected": " What?"},
        {"prompt": CHOSEN[:1], "chosen": CHOSEN[1:], "rejected": REJECTED[1:]},
        # The question is only inside the answers, or in both places.
        {"chosen": CHOSEN, "rejected": REJECTED},
        {"prompt": "Hi", "chosen": CHOSEN, "rejected": REJECTED},
        {"question": "Hi", "chosen": "Hello!", "rejected": "What?"},
        {"instruction": "Hi", "input": "", "chosen": "Hello!", "rejected": "What?"},
        {
            "conversations": [{"from": "human", "value": "Hi"}],
            "chosen": {"from": "gpt", "value": "Hello!"},
            "rejected": {"from": "gpt", "value": "What?"},
        },
        # A cell of a table can hold the messages as text.
        {"chosen": json.dumps(CHOSEN), "rejected": json.dumps(REJECTED)},
    ],
)
def test_a_preference(value: dict[str, Any]) -> None:
    found = row(value)
    assert (found.messages, found.chosen, found.rejected) == (
        (user("Hi"),),
        (said("Hello!"),),
        (said("What?"),),
    )


def test_sharegpt_with_a_call() -> None:
    value = {
        "conversations": [
            {"from": "human", "value": "Weather?"},
            {"from": "function_call", "value": '{"name": "get_weather", "arguments": {"a": 1}}'},
            {"from": "observation", "value": "Rain"},
            {"from": "gpt", "value": "It rains."},
        ],
        "system": "Be short.",
        "tools": json.dumps([WEATHER]),
    }
    found = row(value)
    assert [m.role for m in found.messages] == ["system", "user", "assistant", "tool", "assistant"]
    assert found.messages[2].tool_calls[0] == ToolCall(
        id="call_1", name="get_weather", arguments='{"a": 1}'
    )
    assert found.messages[3].tool_call_id == "call_1"
    assert json.loads(found.tools or "") == [WEATHER]


def test_alpaca_with_earlier_turns() -> None:
    value = {
        "instruction": "Translate.",
        "input": "Haus",
        "output": "house",
        "system": "You are a translator.",
        "history": [["Hello?", "Hello."]],
    }
    assert row(value).messages == (
        system("You are a translator."),
        user("Hello?"),
        said("Hello."),
        user("Translate.\nHaus"),
        said("house"),
    )


@pytest.mark.parametrize("label", [False, 0, "False", "0"])
def test_a_bad_answer_alone_is_not_learned(label: object) -> None:
    rated = {"prompt": "Hi", "completion": "What?", "label": label}
    found = read(rated, PLAIN)
    assert found.row is None
    assert found.problem is not None
    assert "marked as a bad answer" in found.problem


def test_a_good_answer_alone_is_a_row() -> None:
    for label in (True, "true", "1", None):
        found = read({"prompt": "Hi", "completion": "Hello!", "label": label}, PLAIN)
        assert found.row is not None
        assert found.row.messages == (user("Hi"), said("Hello!"))
        assert found.ignored == ()


def test_plain_text_is_a_row_without_a_question() -> None:
    found = read({"text": "Pumps are checked in May.", "url": "https://a.example"}, PLAIN)
    assert found.shape is Shape.TEXT
    assert found.row is not None
    assert found.row.messages == (said("Pumps are checked in May."),)
    assert found.ignored == ("url",)


def test_a_text_with_a_label_is_not_taken_for_plain_text() -> None:
    found = read({"text": "The pump leaks.", "label": "complaint"}, PLAIN)
    assert found.shape is None
    assert found.problem is not None
    assert "Name the columns" in found.problem


def test_a_prompt_with_a_completion() -> None:
    assert row({"prompt": "Hi", "completion": " Hello!"}).messages == (user("Hi"), said("Hello!"))


def test_a_table_with_names_that_the_user_explains() -> None:
    value = {"Frage": "Wie lange?", "Antwort A": "Zehn Tage", "Thema": "Fristen", "Nr": 7}
    unknown = read(value, PLAIN)
    assert (unknown.row, unknown.shape) == (None, None)
    assert "“Frage”, “Antwort A”" in (unknown.problem or "")
    columns = ColumnMap(question="Frage", answer="Antwort A", category="Thema")
    found = read(value, ShapeSettings(columns=columns, split=Split.TEST))
    assert found.row is not None
    assert found.row.messages == (user("Wie lange?"), said("Zehn Tage"))
    assert (found.row.category, found.row.split) == ("Fristen", Split.TEST)
    assert found.ignored == ("Nr",)
    worse = read(
        value | {"Antwort B": "Weiß nicht"},
        ShapeSettings(columns=columns.model_copy(update={"worse_answer": "Antwort B"})),
    )
    assert worse.row is not None
    assert (worse.row.kind, worse.row.rejected) == (RowKind.PREFERENCE, (said("Weiß nicht"),))


def test_a_role_that_nobody_knows_is_asked_about() -> None:
    value = {
        "messages": [
            {"role": "Narrator", "content": "It is night."},
            {"role": "ASSISTANT", "content": "I see."},
        ]
    }
    found = read(value, PLAIN)
    assert (found.problem, found.unknown_role) == (
        "The role “Narrator” is not known.",
        "Narrator",
    )
    known = row(value, ShapeSettings(roles={"Narrator": RoleName.USER}))
    assert [m.role for m in known.messages] == ["user", "assistant"]


@pytest.mark.parametrize(
    ("value", "words"),
    [
        ({"messages": [{"role": "user", "content": "Hi"}]}, "no answer to learn from"),
        ({"question": "Hi", "answer": None}, "no answer to learn from"),
        ({"question": "Hi", "answer": "  "}, "no answer to learn from"),
        ({"instruction": "Hi", "output": None}, "no answer to learn from"),
        ({"messages": "Hi"}, "is no list"),
        ({"messages": ["Hi"]}, "no object with a role"),
        ({"messages": [{"content": "Hi"}]}, "has no role"),
        ({"chosen": "Hello!", "rejected": "What?"}, "no question that they belong to"),
        ({"prompt": "Hi", "chosen": "", "rejected": "What?"}, "better answer is empty"),
        ({"conversations": [{"from": "function_call", "value": "x"}]}, "no valid JSON"),
        (
            {
                "messages": [
                    {"role": "user", "content": [{"type": "image_url", "image_url": {}}]},
                    {"role": "assistant", "content": "A cat"},
                ]
            },
            "no text (image_url)",
        ),
        ({"kind": "chat", "messages": [], "origin": "a dream"}, "one of its fields is wrong"),
        ({"body": "Only a text"}, "say nothing to the app: “body”"),
        ({}, "say nothing to the app: none"),
    ],
)
def test_what_cannot_be_used_says_why(value: dict[str, Any], words: str) -> None:
    found: Reading = read(value, PLAIN)
    assert found.row is None
    assert words in (found.problem or "")


def test_a_text_in_several_parts() -> None:
    parts = [{"type": "text", "text": "Read this."}, {"type": "text", "text": "And that."}]
    value = {"messages": [{"role": "user", "content": parts}, {"role": "model", "content": "OK"}]}
    assert row(value).messages == (user("Read this.\nAnd that."), said("OK"))

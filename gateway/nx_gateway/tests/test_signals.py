"""The signs of a hard case, without a gateway."""

from __future__ import annotations

import json
import math
import random
from typing import Any

import pytest

from nx_gateway import familiar
from nx_gateway.familiar import last_question, learn, unknown_share, words_of
from nx_gateway.settings import Check, Familiar, HardCase
from nx_gateway.signals import (
    Answer,
    Signal,
    SignalKind,
    fits,
    is_new_question,
    look_at,
    unlike_training,
)

EVERY_CHECK = tuple(Check)
CLAIM = {
    "type": "object",
    "properties": {
        "number": {"type": "string"},
        "amount": {"type": ["number", "null"]},
        "kind": {"enum": ["car", "home"]},
        "parts": {"type": "array", "items": {"$ref": "#/$defs/Part"}},
    },
    "required": ["number"],
    "additionalProperties": False,
    "$defs": {"Part": {"type": "object", "properties": {"count": {"type": "integer"}}}},
}
TOOLS = [{"type": "function", "function": {"name": "find_claim", "parameters": CLAIM}}]


def rule(**values: Any) -> HardCase:
    return HardCase.model_validate({"id": "h", "name": "Sample", "to": "t"} | values)


def answer(text: str | None = "Sample", reason: str = "stop", **values: Any) -> Answer:
    result = Answer()
    message = {"role": "assistant", "content": text, **values}
    result.listen({"index": 0, "message": message, "finish_reason": reason})
    return result


def call(arguments: str, name: str = "find_claim") -> Answer:
    function = {"name": name, "arguments": arguments}
    return answer(None, "tool_calls", tool_calls=[{"id": "c", "function": function}])


JSON_OBJECT = {"response_format": {"type": "json_object"}}
JSON_SCHEMA = {"response_format": {"type": "json_schema", "json_schema": {"schema": CLAIM}}}
WITH_TOOLS = {"tools": TOOLS}


@pytest.mark.parametrize(
    ("what", "payload", "given"),
    [
        (None, {}, answer()),
        ("empty", {}, answer(" \n")),
        ("empty", {}, answer(None)),
        (None, {}, answer(None, refusal="Sample: I cannot help with that.")),
        ("cut_off", {}, answer(reason="length")),
        (None, JSON_OBJECT, answer('{"a": 1}')),
        ("not_json", JSON_OBJECT, answer('Here it is: {"a": 1}')),
        ("not_json", JSON_OBJECT, answer("[" * 100_000)),
        ("wrong_fields", JSON_OBJECT, answer("[1]")),
        (None, JSON_SCHEMA, answer('{"number": "1", "amount": null, "parts": [{"count": 2}]}')),
        ("wrong_fields", JSON_SCHEMA, answer('{"amount": 1}')),
        ("wrong_fields", JSON_SCHEMA, answer('{"number": "1", "other": 1}')),
        ("wrong_fields", JSON_SCHEMA, answer('{"number": "1", "parts": [{"count": "2"}]}')),
        (None, WITH_TOOLS | JSON_OBJECT, call('{"number": "1"}')),
        ("unknown_tool", WITH_TOOLS, call('{"number": "1"}', "find_all")),
        ("arguments_not_json", WITH_TOOLS, call('{"number": ')),
        ("wrong_arguments", WITH_TOOLS, call('{"number": 1}')),
        ("wrong_arguments", WITH_TOOLS, call("[]")),
        ("no_tool_call", WITH_TOOLS | {"tool_choice": "required"}, answer()),
    ],
)
def test_checks_that_need_no_right_answer(
    what: str | None, payload: dict[str, Any], given: Answer
) -> None:
    found = look_at(rule(checks=EVERY_CHECK), payload, given)
    assert found == (Signal(kind=SignalKind.FAILED_CHECK, what=what) if what else None)
    # Only the checks that somebody has chosen count.
    assert look_at(rule(least_confidence=0.5), payload, given) is None


@pytest.mark.parametrize(
    ("value", "schema", "good"),
    [
        (1.0, {"type": "integer"}, True),
        (1.5, {"type": "integer"}, False),
        (True, {"type": "integer"}, False),
        (True, {"type": ["boolean", "null"]}, True),
        ("a", {"const": "b"}, False),
        (1, {"anyOf": [{"type": "string"}, {"type": "integer"}]}, True),
        (None, {"anyOf": [{"type": "string"}, {"type": "integer"}]}, False),
        (1, {"allOf": [{"type": "integer"}, {"enum": [2]}]}, False),
        # What this does not know is no reason to pass a request up.
        ("a", {"type": "string", "pattern": "^b$", "minLength": 9}, True),
        ({"x": 1}, {"patternProperties": {"x": {}}, "additionalProperties": False}, True),
        (1, {"$ref": "https://example.com/schema.json"}, True),
        (1, {"$ref": "#/nowhere"}, True),
        (1, {"type": "sample"}, True),
        (1, "no schema", True),
    ],
)
def test_the_parts_of_a_schema_that_count(value: object, schema: object, good: bool) -> None:
    assert fits(value, schema) is good


def test_a_schema_that_points_at_itself_ends() -> None:
    tree = {"$ref": "#"}
    assert fits({}, tree)
    linked: dict[str, Any] = {"properties": {"next": {"$ref": "#"}}, "type": "object"}
    assert fits({"next": {"next": {}}}, linked)
    assert not fits({"next": {"next": 1}}, linked)


def test_confidence_is_the_mean_probability_of_the_tokens() -> None:
    whole, pieces = Answer(), Answer()
    tokens = [{"logprob": math.log(p)} for p in (0.9, 0.4, 0.9)]
    whole.listen({"message": {"content": "abc"}, "logprobs": {"content": tokens}})
    for token in tokens:
        pieces.listen({"index": 0, "delta": {"content": "a"}, "logprobs": {"content": [token]}})
        pieces.listen({"index": 1, "delta": {"content": "b"}, "logprobs": {"content": [token] * 9}})
    expected = (0.9 * 0.4 * 0.9) ** (1 / 3)
    assert whole.confidence == pytest.approx(expected) == pieces.confidence
    found = look_at(rule(least_confidence=0.7), {}, whole)
    assert found == Signal(
        kind=SignalKind.LOW_CONFIDENCE, what="unsure", value=round(expected, 3), limit=0.7
    )
    assert look_at(rule(least_confidence=0.6), {}, whole) is None
    # A model that does not say it is not unsure. Strange values break nothing.
    for logprobs in (None, {}, {"content": None}, {"content": [None, {"logprob": "x"}]}):
        silent = Answer()
        silent.listen({"message": {"content": "a"}, "logprobs": logprobs})
        assert silent.confidence is None
        assert look_at(rule(least_confidence=0.7), {}, silent) is None
    hopeless = Answer()
    hopeless.listen({"message": {}, "logprobs": {"content": [{"logprob": -9999.0}]}})
    assert hopeless.confidence == 0


def test_a_tool_call_in_pieces() -> None:
    result = Answer()
    for function in ({"name": "find_claim", "arguments": ""}, {"arguments": '{"number"'}):
        result.listen({"delta": {"tool_calls": [{"index": 0, "function": function}]}})
    assert look_at(rule(checks=EVERY_CHECK), WITH_TOOLS, result) is not None
    more = {"index": 0, "function": {"arguments": ': "1"}'}}
    result.listen({"delta": {"tool_calls": [more]}, "finish_reason": "tool_calls"})
    assert look_at(rule(checks=EVERY_CHECK), WITH_TOOLS, result) is None


def test_the_question_is_the_last_message_of_the_user() -> None:
    messages = [
        {"role": "user", "content": "First"},
        {"role": "user", "content": [{"type": "text", "text": "Second"}, {"type": "image_url"}]},
        {"role": "assistant", "content": "Third"},
    ]
    assert last_question(messages) == "Second"
    assert last_question(None) == last_question([None, {"role": "user"}]) == ""
    assert is_new_question(messages) and is_new_question([]) and is_new_question(None)
    assert not is_new_question([*messages, {"role": "tool", "content": "x"}])


# Unlike the training data

WORDS = [
    "claim",
    "damage",
    "car",
    "water",
    "roof",
    "broken",
    "window",
    "report",
    "police",
    "date",
    "insured",
    "amount",
]


def question(chance: random.Random, words: int = 12) -> str:
    return " ".join(chance.choice(WORDS) for _ in range(words)) + f" {chance.randrange(10**6)}"


@pytest.fixture(scope="module")
def profile() -> Familiar:
    chance = random.Random(7)
    learned = learn(question(chance) for _ in range(200))
    assert learned is not None
    return learned


def test_unfamiliar_questions(profile: Familiar) -> None:
    chance = random.Random(8)
    assert not any(unlike_training(profile, question(chance)) for _ in range(200))
    # One new name in a question is ordinary.
    assert unlike_training(profile, question(chance) + " Müllerstein") is None
    found = unlike_training(profile, "Please write a poem about the sea for my wedding")
    assert found is not None
    assert (found.kind, found.what, found.value, found.limit) == (
        SignalKind.UNFAMILIAR,
        "unknown_words",
        1.0,
        0.1,
    )
    longer = unlike_training(profile, question(chance, 40))
    assert longer is not None
    assert (longer.what, longer.value, longer.limit) == ("longer_than_training", 41, 20)
    # Too short to say anything.
    assert unlike_training(profile, "Hello, how are you?") is None
    assert unlike_training(profile, "") is None


def test_the_profile_calls_few_unknown_words_known_and_holds_no_text() -> None:
    known = [f"word{chr(97 + a)}{chr(97 + b)}" for a in range(26) for b in range(26)]
    learned = learn(" ".join(known[n : n + 10]) for n in range(0, 676, 2))
    assert learned is not None
    assert unknown_share(learned, known) == 0
    others = [f"other{chr(97 + a)}{chr(97 + b)}" for a in range(26) for b in range(26)]
    assert unknown_share(learned, others) > 0.97
    text = learned.model_dump_json()
    assert "word" not in text.replace("words", "")
    assert len(text) < 2_000


def test_words_of_scripts_without_spaces() -> None:
    assert words_of("Größe 12,5 cm") == ["grösse", "0", "0", "cm"]
    assert words_of("保険の請求") == list("保険の請求")
    assert len(words_of("a " * 10_000)) == familiar.MOST_WORDS_READ


def test_too_little_or_too_much_to_learn_from(monkeypatch: pytest.MonkeyPatch) -> None:
    chance = random.Random(9)
    assert learn(question(chance) for _ in range(49)) is None
    assert learn("Hi there" for _ in range(500)) is None
    monkeypatch.setattr(familiar, "MOST_WORDS_KNOWN", 5)
    assert learn(question(chance) for _ in range(100)) is None


def test_a_signal_survives_a_restart() -> None:
    signal = Signal(kind=SignalKind.LOW_CONFIDENCE, what="unsure", value=0.5, limit=0.7)
    assert Signal.read(json.loads(json.dumps(signal.as_dict()))) == signal

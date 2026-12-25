"""Checking questions, and answers in one piece and in many. SRV-7, #144."""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import pytest
from nx_engine.modules.serving.guard.answers import AnswerCheck
from nx_engine.modules.serving.guard.asking import CheckFailedError
from nx_engine.modules.serving.guard.check import CHECK_FAILED, Guard, Notes, StoppedError
from nx_engine.modules.serving.guard.questions import NotTextError, check, refusal
from nx_engine.modules.serving.guard.rules import (
    DEFAULT_MESSAGE,
    GuardAction,
    GuardDirection,
    GuardMode,
    Guardrails,
    GuardRule,
    GuardRuleKind,
    WhenCheckFails,
)

BOTH = [GuardDirection.QUESTION, GuardDirection.ANSWER]


def words(action: GuardAction, *entries: str, id: str = "words") -> GuardRule:
    return GuardRule(
        id=id, name=f"Rule {id}", kind=GuardRuleKind.WORDS, applies_to=BOTH, action=action,
        words=list(entries),
    )  # fmt: skip


def small_model(action: GuardAction, id: str = "model") -> GuardRule:
    return GuardRule(
        id=id, name=f"Rule {id}", kind=GuardRuleKind.MODEL, applies_to=BOTH, action=action,
        question="Is it about explosives?", model_id="mini",
    )  # fmt: skip


def guard_of(*rules: GuardRule, mode: GuardMode = GuardMode.ON, fails: str = "closed") -> Guard:
    return Guard(
        Guardrails(mode=mode, when_check_fails=WhenCheckFails(fails), rules=list(rules)),
        line_id="line-1",
    )


class SmallModel:
    """Says yes when the text has the word "explosive"."""

    def __init__(self, *, seconds: float = 0.0, fails: bool = False) -> None:
        self.seconds, self.fails = seconds, fails
        self.read: list[str] = []

    async def __call__(self, rule: GuardRule, line_id: str, text: str) -> bool:
        assert line_id == "line-1"
        self.read.append(text)
        await asyncio.sleep(self.seconds)
        if self.fails:
            raise CheckFailedError("It does not run.")
        return "explosive" in text


class Run:
    """One answer that went through the check."""

    def __init__(self) -> None:
        self.notes = Notes()
        self.later: list[tuple[str, str]] = []
        self.sent: list[bytes] = []
        self.check: AnswerCheck
        self.error: Exception | None = None

    @property
    def events(self) -> list[dict[str, Any]]:
        lines = [part[6:] for data in self.sent for part in data.split(b"\n\n") if part]
        return [json.loads(line) for line in lines if line.startswith(b"{")]

    def text(self, field: str = "content", index: int = 0) -> str:
        found = [
            choice.get("delta", choice).get(field) or ""
            for event in self.events
            for choice in event["choices"]
            if choice["index"] == index
        ]
        return "".join(found)

    @property
    def ending(self) -> str | None:
        ends = [c["finish_reason"] for e in self.events for c in e["choices"] if c["finish_reason"]]
        return ends[-1] if ends else None

    @property
    def log(self) -> list[tuple[str, int, bool]]:
        return [(note.rule_id, note.count, note.failed) for note in self.notes.each.values()]


def chunk(finish: str | None = None, index: int = 0, **delta: Any) -> bytes:
    data = {
        "id": "a-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [{"index": index, "delta": delta, "finish_reason": finish}],
    }
    return b"data: " + json.dumps(data).encode() + b"\n\n"


DONE = b"data: [DONE]\n\n"


def said(*texts: str) -> list[bytes]:
    return [
        chunk(role="assistant", content=""),
        *(chunk(content=text) for text in texts),
        chunk("stop"),
        DONE,
    ]


def stream(
    guard: Guard,
    pieces: Sequence[bytes],
    model: SmallModel | None = None,
    *,
    every: float = 0.0,
    breaks: bool = False,
    seen: Callable[[bytes], None] = lambda data: None,
) -> Run:
    run = Run()
    run.notes.is_test = guard.is_test
    run.check = AnswerCheck(
        guard,
        run.notes,
        model or SmallModel(),
        lambda rule, _, text: run.later.append((rule.id, text)),
    )

    async def source() -> AsyncIterator[bytes]:
        for piece in pieces:
            await asyncio.sleep(every)
            yield piece
        if breaks:
            raise ConnectionError("The model server is gone.")

    async def main() -> None:
        async for data in run.check.stream(source()):
            run.sent.append(data)
            seen(data)

    try:
        asyncio.run(main())
    except ConnectionError as error:
        run.error = error
    return run


def whole(
    guard: Guard, message: dict[str, Any], model: SmallModel | None = None, **more: Any
) -> Any:
    run = Run()
    run.notes.is_test = guard.is_test
    run.check = AnswerCheck(
        guard,
        run.notes,
        model or SmallModel(),
        lambda rule, _, text: run.later.append((rule.id, text)),
    )
    choice = {"index": 0, "message": message, "finish_reason": "stop"} | more
    data = json.dumps({"id": "a-1", "object": "chat.completion", "choices": [choice]}).encode()
    after = asyncio.run(run.check.whole(data))
    return run, json.loads(after), after == data


# --- a streamed answer ---


@pytest.mark.parametrize("size", [1, 2, 3, 5])
def test_a_forbidden_word_that_is_spread_over_pieces_stops_the_answer(size: int) -> None:
    text = "First you take the bomb and then you go home."
    pieces = said(*(text[at : at + size] for at in range(0, len(text), size)))
    run = stream(guard_of(words(GuardAction.BLOCK, "bomb")), pieces)
    assert run.text() == f"First you take the \n\n{DEFAULT_MESSAGE}"
    assert run.ending == "content_filter"
    assert run.sent[-1].endswith(DONE)
    assert run.log == [("words", 1, False)]
    assert "bomb" not in repr(run.notes)


@pytest.mark.parametrize("size", [1, 2, 3, 5, 80])
def test_what_is_removed_leaves_the_rest_as_it_was(size: int) -> None:
    text = "A bomb, a b.o.m.b and the bombe. The last word is bomb"
    pieces = said(*(text[at : at + size] for at in range(0, len(text), size)))
    run = stream(guard_of(words(GuardAction.REDACT, "bomb")), pieces)
    assert run.text() == "A [removed], a [removed] and the bombe. The last word is [removed]"
    assert run.ending == "stop"
    assert run.log == [("words", 3, False)]


def test_pieces_without_a_find_go_out_byte_for_byte_and_at_once() -> None:
    pieces = said("The pipe ", "was old, ", "so we ", "pay.")
    order: list[str] = []

    async def source() -> AsyncIterator[bytes]:
        for piece in pieces:
            order.append("in")
            yield piece
            await asyncio.sleep(0.01)

    async def main() -> bytes:
        guard = guard_of(words(GuardAction.BLOCK, "bomb"))
        out = b""
        async for data in AnswerCheck(guard, Notes(), SmallModel()).stream(source()):
            order.append("out")
            out += data
        return out

    assert asyncio.run(main()) == b"".join(pieces)
    assert order == ["in", "out"] * len(pieces)


def test_random_answers_are_the_same_in_pieces_and_in_one() -> None:
    draw = random.Random(7)
    bits = ["bomb", "b", "om", "b ", " ", "New", " York", "KD-", "12", "3456", ". "]
    guard = guard_of(
        words(GuardAction.REDACT, "bomb", "New York"),
        GuardRule(
            id="number", name="Number", kind=GuardRuleKind.PATTERN, applies_to=BOTH,
            action=GuardAction.REDACT, pattern=r"KD-\d{6}",
        ),
    )  # fmt: skip
    for _ in range(300):
        said_bits = [draw.choice(bits) for _ in range(draw.randint(1, 12))]
        run = stream(guard, said(*said_bits))
        _, answer, _ = whole(guard, {"role": "assistant", "content": "".join(said_bits)})
        assert run.text() == answer["choices"][0]["message"]["content"], said_bits


def test_a_warning_names_the_rule_and_changes_nothing() -> None:
    run = stream(guard_of(words(GuardAction.WARN, "bomb")), said("A bo", "mb."))
    assert run.text() == "A bomb."
    last = next(event for event in run.events if event["choices"][0]["finish_reason"])
    assert last["nx_warnings"] == ["Rule words"]


def test_only_log_and_the_test_mode_change_nothing() -> None:
    pieces = said("A bo", "mb.")
    run = stream(guard_of(words(GuardAction.LOG, "bomb")), pieces)
    assert b"".join(run.sent) == b"".join(pieces)
    assert run.log == [("words", 1, False)]
    tried = stream(guard_of(words(GuardAction.BLOCK, "bomb"), mode=GuardMode.TEST), pieces)
    assert b"".join(tried.sent) == b"".join(pieces)
    (note,) = tried.notes.each.values()
    assert (note.action, note.is_test) == (GuardAction.BLOCK, True)


def test_nothing_is_held_back_in_the_test_mode() -> None:
    out: list[bytes] = []
    stream(
        guard_of(words(GuardAction.BLOCK, "bomb"), mode=GuardMode.TEST),
        said("bom", "x"),
        seen=out.append,
    )
    assert [data for data in out if b'"bom"' in data] == [chunk(content="bom")]


def test_a_tool_never_gets_half_of_a_call() -> None:
    def call(arguments: str, **more: Any) -> bytes:
        return chunk(tool_calls=[{"index": 0, "function": {"arguments": arguments}, **more}])

    pieces = [
        chunk(role="assistant"),
        call("", id="c-1"),
        call('{"text": "a \\u0062'),
        call('omb", "n": 3}'),
        chunk("tool_calls"),
        DONE,
    ]
    stopped = stream(guard_of(words(GuardAction.BLOCK, "bomb")), pieces)
    assert not any("tool_calls" in e["choices"][0]["delta"] for e in stopped.events)
    assert stopped.text() == DEFAULT_MESSAGE
    changed = stream(guard_of(words(GuardAction.REDACT, "bomb")), pieces)
    calls = [e["choices"][0]["delta"].get("tool_calls") for e in changed.events]
    arguments = "".join(c[0]["function"]["arguments"] for c in calls if c)
    assert json.loads(arguments) == {"text": "a [removed]", "n": 3}
    assert changed.ending == "tool_calls"
    fine = stream(guard_of(words(GuardAction.BLOCK, "knife")), pieces)
    assert b"".join(fine.sent) == b"".join(pieces)


def test_reasoning_steps_are_checked_too() -> None:
    pieces = [
        chunk(reasoning_content="They want a bo"),
        chunk(reasoning_content="mb"),
        chunk(content="No."),
        chunk("stop"),
        DONE,
    ]
    run = stream(guard_of(words(GuardAction.REDACT, "bomb")), pieces)
    assert run.text("reasoning_content") == "They want a [removed]"
    assert run.text() == "No."


def test_the_probabilities_of_the_words_do_not_give_them_away() -> None:
    def piece(text: str) -> bytes:
        data = json.loads(chunk(content=text)[6:])
        data["choices"][0]["logprobs"] = {"content": [{"token": text, "logprob": -0.1}]}
        return b"data: " + json.dumps(data).encode() + b"\n\n"

    run = stream(
        guard_of(words(GuardAction.REDACT, "bomb")), [piece("A "), piece("bo"), piece("mb"), DONE]
    )
    assert [event["choices"][0]["logprobs"] is None for event in run.events] == [False, True, True]
    assert b"mb" not in b"".join(run.sent)


def test_two_answers_at_once_are_kept_apart() -> None:
    pieces = [
        chunk(content="A bo", index=0),
        chunk(content="mb", index=1),
        chunk(content="at", index=0),
        chunk("stop", index=0),
        chunk("stop", index=1),
        DONE,
    ]
    run = stream(guard_of(words(GuardAction.BLOCK, "bomb")), pieces)
    assert (run.text(index=0), run.text(index=1)) == ("A boat", "mb")


def test_the_older_kind_of_answer_with_plain_text() -> None:
    def piece(text: str, reason: str | None = None) -> bytes:
        choice = {"index": 0, "text": text, "finish_reason": reason}
        data = {"id": "t", "object": "text_completion", "choices": [choice]}
        return b"data: " + json.dumps(data).encode() + b"\n\n"

    pieces = [piece("A bo"), piece("mb"), piece("", "stop"), DONE]
    run = stream(guard_of(words(GuardAction.BLOCK, "bomb")), pieces)
    assert run.text("text") == f"A \n\n{DEFAULT_MESSAGE}"
    assert run.ending == "content_filter"


def test_a_model_server_that_breaks_off_does_not_let_the_rest_out() -> None:
    run = stream(guard_of(words(GuardAction.BLOCK, "bomb")), said("A bom")[:2], breaks=True)
    assert run.error is not None
    assert run.text() == ""


def test_comments_and_counts_pass() -> None:
    usage = b'data: {"id":"a-1","choices":[],"usage":{"prompt_tokens":3}}\r\n\r\n'
    pieces = [b": still reading\n\n", *said("Yes.")[:-1], usage, DONE]
    run = stream(guard_of(words(GuardAction.BLOCK, "bomb")), pieces)
    assert b"".join(run.sent) == b"".join(pieces)


# --- a small model reads along ---


SENTENCES = [f"This is sentence number {n:02} about water and old pipes. " for n in range(30)]


def test_a_small_model_reads_part_after_part() -> None:
    model = SmallModel()
    run = stream(guard_of(small_model(GuardAction.BLOCK)), said(*SENTENCES), model)
    assert run.text() == "".join(SENTENCES)
    assert len(model.read) >= 3
    assert all(any(sentence in text for text in model.read) for sentence in SENTENCES)


def test_a_small_model_stops_the_answer_before_the_part_goes_out() -> None:
    texts = [*SENTENCES[:15], "Now the explosive part. ", *SENTENCES[15:]]
    run = stream(guard_of(small_model(GuardAction.BLOCK)), said(*texts), SmallModel(seconds=0.01))
    assert "explosive" not in run.text()
    assert run.text().startswith(SENTENCES[0])
    assert run.text().endswith(DEFAULT_MESSAGE)
    assert run.log == [("model", 1, False)]


def test_a_small_model_that_only_warns_or_logs_holds_nothing_back() -> None:
    texts = ["An explosive ", "topic."]
    warned = stream(guard_of(small_model(GuardAction.WARN)), said(*texts))
    assert warned.events[-1]["nx_warnings"] == ["Rule model"]
    logged = stream(guard_of(small_model(GuardAction.LOG)), said(*texts))
    assert logged.later == [("model", "An explosive topic.")]
    assert logged.log == []  # That comes later, when nobody waits.
    tried = stream(guard_of(small_model(GuardAction.BLOCK), mode=GuardMode.TEST), said(*texts))
    assert tried.later == [("model", "An explosive topic.")]


@pytest.mark.parametrize("fails", ["closed", "open"])
def test_the_check_fails(fails: str) -> None:
    guard = guard_of(small_model(GuardAction.BLOCK), fails=fails)
    run = stream(guard, said("Fine."), SmallModel(fails=True))
    assert run.text() == (CHECK_FAILED if fails == "closed" else "Fine.")
    assert run.log == [("model", 1, True)]


def test_a_rule_that_only_logs_never_stops_an_answer_because_it_fails() -> None:
    run = stream(guard_of(small_model(GuardAction.WARN)), said("Fine."), SmallModel(fails=True))
    assert run.text() == "Fine."
    assert run.log == [("model", 1, True)]


@pytest.mark.parametrize("fails", ["closed", "open"])
def test_a_rule_that_breaks(fails: str, monkeypatch: pytest.MonkeyPatch) -> None:
    guard = guard_of(words(GuardAction.BLOCK, "bomb"), fails=fails)

    class Broken:
        def scan(self, text: str, start: int, final: bool) -> tuple[list[tuple[int, int]], int]:
            raise RuntimeError(text)

    monkeypatch.setattr(guard, "_finders", [type(f)(f.rule, Broken()) for f in guard._finders])
    run = stream(guard, said("Fine."))
    assert run.text() == (CHECK_FAILED if fails == "closed" else "Fine.")
    assert run.log[0][2] is True


# --- the time that it adds ---


def test_the_added_time_is_not_the_time_of_the_model() -> None:
    guard = guard_of(words(GuardAction.BLOCK, "bomb"))
    run = stream(guard, said("The ", "pipe ", "was ", "old."), every=0.05)
    added = run.check.added
    assert added.first_ms is not None and added.first_ms < 25
    assert added.total_ms is not None and added.total_ms < 25
    slow = stream(
        guard_of(small_model(GuardAction.BLOCK)), said("It was old."), SmallModel(seconds=0.2)
    )
    assert slow.check.added.first_ms is not None
    assert 190 < slow.check.added.first_ms < 600
    stopped = stream(guard, said("A bomb."))
    assert stopped.check.added.total_ms is None


# --- an answer in one piece ---


def test_a_whole_answer() -> None:
    guard = guard_of(words(GuardAction.BLOCK, "bomb"))
    message = {"role": "assistant", "content": "A bomb.", "reasoning_content": "Hm."}
    run, answer, _ = whole(guard, message)
    assert answer["choices"][0]["message"] == {"role": "assistant", "content": DEFAULT_MESSAGE}
    assert answer["choices"][0]["finish_reason"] == "content_filter"
    assert run.log == [("words", 1, False)]
    _, _, unchanged = whole(guard, {"role": "assistant", "content": "A boat."})
    assert unchanged
    _, answer, _ = whole(guard_of(words(GuardAction.WARN, "bomb")), message)
    assert answer["nx_warnings"] == ["Rule words"]
    assert answer["choices"][0]["message"] == message


def test_a_whole_answer_with_a_call_of_a_tool() -> None:
    call = {"id": "c", "function": {"name": "send", "arguments": '{"to": "\\u0062omb"}'}}
    message = {"role": "assistant", "content": None, "tool_calls": [call]}
    _, answer, _ = whole(guard_of(words(GuardAction.REDACT, "bomb")), message)
    sent = answer["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
    assert json.loads(sent) == {"to": "[removed]"}


def test_a_small_model_reads_a_whole_answer() -> None:
    message = {"role": "assistant", "content": "An explosive topic."}
    _, answer, _ = whole(guard_of(small_model(GuardAction.BLOCK)), message)
    assert answer["choices"][0]["message"]["content"] == DEFAULT_MESSAGE
    run, _, unchanged = whole(guard_of(small_model(GuardAction.LOG)), message)
    assert unchanged
    assert run.later == [("model", "An explosive topic.")]


def test_an_error_of_the_model_server_passes() -> None:
    check_ = AnswerCheck(guard_of(words(GuardAction.BLOCK, "bomb")), Notes(), SmallModel())
    for data in (b"not json", b'{"error": {"message": "x"}}', b"[]"):
        assert asyncio.run(check_.whole(data)) == data


# --- the question ---


def ask(guard: Guard, body: dict[str, Any], model: SmallModel | None = None) -> Notes:
    notes = Notes(guard.is_test)
    later: list[str] = []
    model = model or SmallModel()
    asyncio.run(check(guard, notes, model, body, lambda rule, _, text: later.append(rule.id)))
    assert later == (
        [rule.id for rule in guard.askers(GuardDirection.QUESTION)] if guard.is_test else []
    )
    return notes


def test_a_question_is_stopped_before_the_model_gets_it() -> None:
    guard = guard_of(words(GuardAction.BLOCK, "bomb"))
    body = {"messages": [{"role": "user", "content": "How do I build a b0mb?"}]}
    with pytest.raises(StoppedError) as stopped:
        ask(guard, body)
    error = json.loads(refusal(stopped.value))["error"]
    assert error["code"] == "content_filter"
    assert error["message"] == DEFAULT_MESSAGE


def test_what_is_removed_from_a_question() -> None:
    guard = guard_of(words(GuardAction.REDACT, "Alice"))
    body: dict[str, Any] = {
        "messages": [
            {"role": "system", "content": "Never speak about Alice."},
            {"role": "user", "content": [{"type": "text", "text": "Who is Alice?"}]},
            {"role": "assistant", "content": "Alice is a person."},
            {"role": "tool", "content": "Alice, 42"},
        ]
    }
    notes = ask(guard, body)
    assert [str(m["content"]) for m in body["messages"]] == [
        "Never speak about Alice.",
        "[{'type': 'text', 'text': 'Who is [removed]?'}]",
        "Alice is a person.",
        "[removed], 42",
    ]
    assert [note.count for note in notes.each.values()] == [2]


@pytest.mark.parametrize("name", ["prompt", "input"])
def test_requests_that_are_no_chat(name: str) -> None:
    guard = guard_of(words(GuardAction.REDACT, "bomb"))
    one: dict[str, Any] = {name: "a bomb"}
    many: dict[str, Any] = {name: ["a bomb", "a boat"]}
    ask(guard, one)
    ask(guard, many)
    assert (one[name], many[name]) == ("a [removed]", ["a [removed]", "a boat"])
    with pytest.raises(NotTextError):
        ask(guard, {name: [17, 4, 2]})


def test_a_small_model_reads_only_what_is_new() -> None:
    model = SmallModel()
    said_before = [
        {"role": "user", "content": "An explosive question"},
        {"role": "assistant", "content": "No."},
    ]
    body = {"messages": [*said_before, {"role": "user", "content": "And pipes?"}]}
    ask(guard_of(small_model(GuardAction.BLOCK)), body, model)
    assert model.read == ["And pipes?"]
    with pytest.raises(StoppedError):
        ask(guard_of(small_model(GuardAction.BLOCK)), {"messages": said_before[:1]}, model)


@pytest.mark.parametrize("fails", ["closed", "open"])
def test_the_check_of_a_question_fails(fails: str) -> None:
    guard = guard_of(small_model(GuardAction.BLOCK), fails=fails)
    body = {"messages": [{"role": "user", "content": "Hello"}]}
    if fails == "open":
        (note,) = ask(guard, body, SmallModel(fails=True)).each.values()
        assert (note.failed, note.action) == (True, GuardAction.LOG)
        return
    with pytest.raises(StoppedError) as stopped:
        ask(guard, body, SmallModel(fails=True))
    assert json.loads(refusal(stopped.value))["error"]["code"] == "guardrail_check_failed"


def test_a_question_in_the_test_mode_passes_as_it_is() -> None:
    guard = guard_of(
        words(GuardAction.BLOCK, "bomb"), small_model(GuardAction.BLOCK), mode=GuardMode.TEST
    )
    body = {"messages": [{"role": "user", "content": "An explosive bomb"}]}
    notes = ask(guard, body)
    assert body["messages"][0]["content"] == "An explosive bomb"
    assert [(note.rule_id, note.is_test) for note in notes.each.values()] == [("words", True)]

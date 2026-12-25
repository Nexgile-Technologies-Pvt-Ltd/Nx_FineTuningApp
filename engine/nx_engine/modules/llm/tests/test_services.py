"""Each service in its own words: what we send, and what we read. Without a network."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import httpx
import pytest

from nx_engine.contracts.llm import Message
from nx_engine.modules.llm.services import (
    AnthropicService,
    GoogleService,
    OpenAiService,
    read_embeddings,
)
from nx_engine.modules.llm.wire import (
    Answer,
    Ask,
    Finish,
    Service,
    Trouble,
    read_pieces,
    take_out_reasoning,
)

from .stand_in import Reply, anthropic_says, google_says, openai_says

NOTHING: frozenset[str] = frozenset()
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"label": {"type": "string", "maxLength": 9}},
    "required": ["label"],
}
ASK = Ask(
    model_name="sample-model",
    messages=(
        Message(role="system", content="Be short."),
        Message(role="user", content="One?"),
        Message(role="assistant", content="Two."),
        Message(role="user", content="Three?"),
    ),
    max_output_tokens=100,
    max_reasoning_tokens=50,
    top_p=0.9,
    seed=7,
    stop=("END",),
)
OPENAI = OpenAiService(limit_name="max_completion_tokens", says_store=True)


def read(service: Service, reply: Reply) -> tuple[Answer, str]:
    answer, live = Answer(), ""
    for piece in reply.pieces:
        if not isinstance(piece, str):
            live += service.read(piece, answer)
    return answer, live


# --- what we send --------------------------------------------------------------


def test_question_for_openai() -> None:
    call = OPENAI.ask(ASK, NOTHING)
    assert call.path == "/chat/completions"
    assert call.not_used == ()
    assert call.body == {
        "model": "sample-model",
        "messages": [{"role": m.role, "content": m.content} for m in ASK.messages],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_completion_tokens": 150,
        "temperature": 0.0,
        "top_p": 0.9,
        "seed": 7,
        "stop": ["END"],
        "store": False,
    }


def test_settings_that_openai_turned_down_stay_out_and_are_named() -> None:
    call = OPENAI.ask(ASK, frozenset({"temperature", "stop", "store"}))
    assert not call.body.keys() & {"temperature", "stop", "store"}
    assert call.not_used == ("temperature", "stop")


def test_services_with_the_old_name_of_the_limit() -> None:
    assert OpenAiService().ask(ASK, NOTHING).body["max_tokens"] == 150
    changed = OpenAiService().ask(ASK, frozenset({"max_tokens"})).body
    assert changed["max_completion_tokens"] == 150
    assert "max_tokens" not in changed


def test_xai_counts_only_the_visible_answer() -> None:
    service = OpenAiService(limit_name="max_completion_tokens", limit_covers_reasoning=False)
    assert service.ask(ASK, NOTHING).body["max_completion_tokens"] == 100


def test_strict_schema_only_when_openai_can_enforce_it() -> None:
    strict = OPENAI.ask(replace(ASK, schema=SCHEMA), NOTHING).body["response_format"]
    assert strict["json_schema"]["strict"] is True
    assert strict["json_schema"]["schema"]["additionalProperties"] is False
    optional = {**SCHEMA, "required": []}
    loose = OPENAI.ask(replace(ASK, schema=optional), NOTHING).body["response_format"]
    assert loose["json_schema"] == {"name": "answer", "schema": optional, "strict": False}


def test_model_servers_on_this_computer_switch_reasoning_steps() -> None:
    service = OpenAiService(switches_reasoning=True)
    off = service.ask(replace(ASK, max_reasoning_tokens=0), NOTHING).body
    assert off["chat_template_kwargs"] == {"enable_thinking": False}
    assert service.ask(ASK, NOTHING).body["chat_template_kwargs"] == {"enable_thinking": True}


def test_question_for_claude() -> None:
    call = AnthropicService().ask(replace(ASK, schema=SCHEMA), NOTHING)
    assert call.path == "/v1/messages"
    assert call.body["system"] == "Be short."
    assert [turn["role"] for turn in call.body["messages"]] == ["user", "assistant", "user"]
    assert call.body["max_tokens"] == 150
    assert call.body["stop_sequences"] == ["END"]
    form = call.body["output_config"]["format"]["schema"]
    assert form["properties"]["label"] == {"type": "string", "description": "(maxLength: 9)"}
    # This version of the API refuses the first three. The last would let another model answer.
    assert not call.body.keys() & {"temperature", "top_p", "top_k", "fallbacks"}
    assert call.not_used == ("temperature", "top_p", "seed")
    assert AnthropicService().headers("k") == {"x-api-key": "k", "anthropic-version": "2026-10-21"}


def test_question_for_gemini() -> None:
    call = GoogleService().ask(replace(ASK, schema=SCHEMA), NOTHING)
    assert call.path == "/models/sample-model:streamGenerateContent?alt=sse"
    assert call.body["store"] is False
    assert call.body["systemInstruction"] == {"parts": [{"text": "Be short."}]}
    assert [turn["role"] for turn in call.body["contents"]] == ["user", "model", "user"]
    assert call.body["generationConfig"] == {
        "maxOutputTokens": 150,
        "seed": 7,
        "stopSequences": ["END"],
        "responseMimeType": "application/json",
        "responseJsonSchema": SCHEMA,
    }
    assert "key" not in call.path
    assert GoogleService().headers("k") == {"x-goog-api-key": "k"}


# --- what we read --------------------------------------------------------------


def test_answer_of_openai() -> None:
    usage = {
        "prompt_tokens": 20,
        "completion_tokens": 9,
        "total_tokens": 29,
        "prompt_tokens_details": {"cached_tokens": 16},
    }
    answer, live = read(OPENAI, openai_says("Hello wörld", reasoning="Hmm.", usage=usage))
    assert answer.text == live == "Hello wörld"
    assert answer.reasoning == "Hmm."
    assert answer.finish is Finish.DONE
    assert answer.model_version == "sample-model-0001"
    assert (answer.input_tokens, answer.output_tokens) == (20, 9)
    assert answer.cached_input_tokens == 16


def test_reasoning_steps_of_xai_are_paid_too() -> None:
    usage = {"prompt_tokens": 32, "completion_tokens": 9, "total_tokens": 135}
    answer, _ = read(OPENAI, openai_says("Hi", finish="end_turn", usage=usage))
    assert answer.output_tokens == 103
    assert answer.finish is Finish.DONE


def test_answer_of_claude() -> None:
    answer, live = read(AnthropicService(), anthropic_says("Hello", thinking="Hmm."))
    assert answer.text == live == "Hello"
    assert answer.reasoning == "Hmm."
    assert answer.finish is Finish.DONE
    assert answer.model_version == "claude-sample-0001"
    assert (answer.input_tokens, answer.output_tokens) == (11, 7)
    assert (answer.cached_input_tokens, answer.cache_write_tokens) == (4, 2)


def test_answer_of_gemini() -> None:
    answer, live = read(GoogleService(), google_says("Hello", thought="Hmm."))
    assert answer.text == live == "Hello"
    assert answer.reasoning == "Hmm."
    assert answer.finish is Finish.DONE
    assert answer.model_version == "gemini-sample-0001"
    assert (answer.input_tokens, answer.output_tokens, answer.cached_input_tokens) == (11, 7, 4)


@pytest.mark.parametrize(
    ("service", "reply", "finish"),
    [
        (OPENAI, openai_says("Hel", finish="length"), Finish.LENGTH),
        (OPENAI, openai_says("", finish="content_filter"), Finish.REFUSED),
        (OPENAI, openai_says("", finish="something_new"), Finish.BROKEN),
        (AnthropicService(), anthropic_says("Hel", stop="max_tokens"), Finish.LENGTH),
        (
            AnthropicService(),
            anthropic_says("H", stop="model_context_window_exceeded"),
            Finish.LENGTH,
        ),
        (AnthropicService(), anthropic_says("", stop="refusal"), Finish.REFUSED),
        (
            AnthropicService(),
            anthropic_says("{", stop="schema_enforcement_failed"),
            Finish.NOT_IN_SCHEMA,
        ),
        (AnthropicService(), anthropic_says("", stop="tool_use"), Finish.BROKEN),
        (GoogleService(), google_says("Hel", finish="MAX_TOKENS"), Finish.LENGTH),
        (GoogleService(), google_says("", finish="SAFETY"), Finish.REFUSED),
        (GoogleService(), google_says("", finish="OTHER"), Finish.BROKEN),
    ],
)
def test_why_an_answer_ended(service: Service, reply: Reply, finish: Finish) -> None:
    assert read(service, reply)[0].finish is finish


def test_refusals_that_come_another_way() -> None:
    answer = Answer()
    OPENAI.read({"choices": [{"delta": {"refusal": "I cannot"}, "finish_reason": None}]}, answer)
    OPENAI.read({"choices": [{"delta": {}, "finish_reason": "stop"}]}, answer)
    assert answer.finish is Finish.REFUSED
    answer = Answer()
    GoogleService().read({"promptFeedback": {"blockReason": "SAFETY"}}, answer)
    assert (answer.finish, answer.finish_name) == (Finish.REFUSED, "SAFETY")


# --- errors --------------------------------------------------------------------


def error(service: Service, status: int, body: Any, **headers: str) -> Trouble:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return service.trouble(status, httpx.Headers(named), body)


@pytest.mark.parametrize(
    ("status", "code", "ours", "may_retry"),
    [
        (401, "invalid_api_key", "key_not_accepted", False),
        (404, "model_not_found", "model_not_found", False),
        (400, "context_length_exceeded", "text_too_long", False),
        (400, "invalid_request_error", "request_not_accepted", False),
        (429, "rate_limit_exceeded", "service_busy", True),
        (429, "insufficient_quota", "money_used_up", False),
        (429, "credit_balance_exhausted", "money_used_up", False),
        (500, "server_error", "service_failed", True),
        (503, "overloaded", "service_busy", True),
        (504, "", "service_too_slow", True),
    ],
)
def test_errors_of_openai(status: int, code: str, ours: str, may_retry: bool) -> None:
    trouble = error(OPENAI, status, {"error": {"code": code, "message": "TOP SECRET PROMPT"}})
    assert (trouble.code, trouble.may_retry) == (ours, may_retry)
    assert "SECRET" not in f"{trouble!r} {vars(trouble)}"


def test_a_sentence_is_never_taken_for_a_code() -> None:
    trouble = error(OPENAI, 400, {"error": {"code": "You said: TOP SECRET PROMPT"}})
    assert trouble.service_code == ""


def test_the_setting_that_openai_names() -> None:
    body = {"error": {"code": "unsupported_parameter", "param": "temperature"}}
    assert error(OPENAI, 400, body).setting == "temperature"
    body = {"error": {"code": "invalid", "param": "response_format.json_schema.schema"}}
    assert error(OPENAI, 400, body).setting == "response_format"


def test_errors_of_claude() -> None:
    service = AnthropicService()
    busy = error(
        service, 529, {"type": "error", "error": {"type": "overloaded_error"}}, retry_after="3"
    )
    assert (busy.code, busy.is_busy, busy.wait_seconds) == ("service_busy", True, 3.0)
    told = error(service, 429, {"error": {"type": "rate_limit_error"}}, x_should_retry="false")
    assert not told.may_retry
    with pytest.raises(Trouble) as inside:
        service.read({"type": "error", "error": {"type": "overloaded_error"}}, Answer())
    assert inside.value.code == "service_busy"


def test_errors_of_gemini() -> None:
    info = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "35.5s"}
    body = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [info]}}
    trouble = error(GoogleService(), 429, body)
    assert (trouble.code, trouble.wait_seconds) == ("service_busy", 35.5)
    with pytest.raises(Trouble) as inside:
        GoogleService().read(body, Answer())
    assert inside.value.is_busy


def test_an_error_inside_a_stream_of_openai() -> None:
    with pytest.raises(Trouble) as inside:
        OPENAI.read({"error": {"message": "x", "type": "server_error"}}, Answer())
    assert inside.value.code == "service_failed"
    assert inside.value.may_retry


@pytest.mark.parametrize("service", [OPENAI, AnthropicService(), GoogleService()])
@pytest.mark.parametrize("body", [None, [], "text", {"error": "text"}, {"error": {"code": 5}}])
def test_error_bodies_in_no_known_form(service: Service, body: Any) -> None:
    assert error(service, 500, body).code == "service_failed"


# --- counting, lists and vectors -----------------------------------------------


def test_each_service_counts_in_its_own_way() -> None:
    claude = AnthropicService().count(ASK)
    assert claude is not None
    assert claude.path == "/v1/messages/count_tokens"
    assert "max_tokens" not in claude.body
    assert AnthropicService().read_count({"input_tokens": 12}) == 12
    gemini = GoogleService().count(ASK)
    assert gemini is not None
    assert gemini.body["generateContentRequest"]["model"] == "models/sample-model"
    assert GoogleService().read_count({"totalTokens": 12}) == 12
    assert OPENAI.count(ASK) is None
    llama = OpenAiService(counts_with="content")
    assert "One?" in llama.count(ASK).body["content"]  # type: ignore[union-attr]
    assert llama.read_count({"tokens": [1, 2, 3]}) == 3
    vllm = OpenAiService(counts_with="messages")
    assert vllm.count(ASK).body["messages"]  # type: ignore[union-attr]
    assert vllm.read_count({"count": 4, "max_model_len": 99}) == 4


def test_lists_of_models() -> None:
    assert OPENAI.read_models({"data": [{"id": "a"}, {}, 5]}) == ["a"]
    assert AnthropicService().read_models({"data": [{"id": "a"}]}) == ["a"]
    assert GoogleService().read_models({"models": [{"name": "models/a"}, {}]}) == ["a"]


def test_vectors_come_back_in_the_order_of_the_texts() -> None:
    rows = [{"index": 1, "embedding": [2, 3]}, {"index": 0, "embedding": [0, 1]}]
    body = {"data": rows, "model": "m", "usage": {"prompt_tokens": 5}}
    assert read_embeddings(body, 2) == ([(0.0, 1.0), (2.0, 3.0)], "m", 5)
    for wrong in (3, 1):
        with pytest.raises(Trouble):
            read_embeddings(body, wrong)


# --- pieces of a stream --------------------------------------------------------


def pieces_of(data: bytes, size: int) -> list[Any]:
    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(data), size):
            yield data[start : start + size]

    async def collect() -> list[Any]:
        return [piece async for piece in read_pieces(chunks())]

    return asyncio.run(collect())


@pytest.mark.parametrize("size", [1, 2, 3, 7, 1000])
def test_pieces_may_be_cut_anywhere(size: int) -> None:
    data = (
        ': a comment\r\n\r\nevent: x\r\ndata: {"a": "ä\u2028b"}\r\n\r\n'
        'data:{"a":\ndata: 2}\n\ndata: [DONE]\n\ndata: {"a": 3}'
    ).encode()
    assert pieces_of(data, size) == [{"a": "ä\u2028b"}, {"a": 2}, {"a": 3}]


@pytest.mark.parametrize("data", [b"data: {broken\n\n", b"data: 5\n\n"])
def test_a_piece_that_is_no_json_object(data: bytes) -> None:
    with pytest.raises(Trouble) as error:
        pieces_of(data, 100)
    assert error.value.code == "answer_not_readable"


@pytest.mark.parametrize(
    ("text", "answer", "steps"),
    [
        ("<think>\nTwo steps.\n</think>\n\nThe answer.", "The answer.", "Two steps."),
        ("Two steps.\n</think>\n\nThe answer.", "The answer.", "Two steps."),
        ("<think>Cut off in the mid", "", "Cut off in the mid"),
        ("<think>\n\n</think>\n\nThe answer.", "The answer.", ""),
        ("Close <think> with </think>.", "Close <think> with </think>.", ""),
        ("No steps at all.", "No steps at all.", ""),
    ],
)
def test_reasoning_steps_inside_the_text(text: str, answer: str, steps: str) -> None:
    """From a server that does not know the marks of its model."""
    found = Answer(text=text)
    take_out_reasoning(found)
    assert (found.text, found.reasoning) == (answer, steps)

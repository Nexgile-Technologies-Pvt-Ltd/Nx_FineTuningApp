"""Services that speak like OpenAI's Chat Completions: OpenAI, xAI, many others, and the model
server on this computer.

Read on 2026-12-25:
https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create.md
https://docs.x.ai/developers/rest-api-reference/inference/chat-completions.md
https://raw.githubusercontent.com/ggml-org/llama.cpp/HEAD/tools/server/README.md
https://github.com/vllm-project/vllm/blob/main/docs/features/reasoning_outputs.md
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from nx_engine.modules.llm import schemas
from nx_engine.modules.llm.services.common import as_mapping, number, short, trouble_from
from nx_engine.modules.llm.wire import Answer, Ask, Finish, HttpCall, Trouble

#: `end_turn` is a word of xAI.
_FINISH = {
    "stop": Finish.DONE,
    "end_turn": Finish.DONE,
    "length": Finish.LENGTH,
    "content_filter": Finish.REFUSED,
}

_SETTINGS = (
    "temperature",
    "top_p",
    "seed",
    "stop",
    "response_format",
    "stream_options",
    "store",
    "max_tokens",
)


@dataclass(frozen=True, slots=True)
class OpenAiService:
    limit_name: str = "max_tokens"
    """OpenAI and xAI call it `max_completion_tokens`. Most others know only the old name."""

    limit_covers_reasoning: bool = True
    """xAI counts only the visible answer."""

    says_store: bool = False
    """OpenAI can keep answers for later. This says no each time (`store: false`)."""

    counts_with: str = ""
    """How a model server on this computer counts tokens: "content" for llama.cpp, "messages"
    for vLLM. Empty when it cannot."""

    switches_reasoning: bool = False
    """Both of these servers can switch the reasoning steps of a model on and off. Without the
    switch, many open models use up the room for the answer with reasoning steps."""

    def headers(self, key: str) -> Mapping[str, str]:
        return {"Authorization": f"Bearer {key}"} if key else {}

    def ask(self, ask: Ask, without: frozenset[str]) -> HttpCall:
        limit = ask.most_tokens if self.limit_covers_reasoning else ask.max_output_tokens
        settings: dict[str, Any] = {"temperature": ask.temperature}
        if ask.top_p is not None:
            settings["top_p"] = ask.top_p
        if ask.seed is not None:
            settings["seed"] = ask.seed
        if ask.stop:
            settings["stop"] = list(ask.stop)
        extras: dict[str, Any] = {"stream_options": {"include_usage": True}}
        if self.says_store:
            extras["store"] = False
        if ask.schema is not None:
            extras["response_format"] = _format(ask.schema)
        if self.switches_reasoning:
            extras["chat_template_kwargs"] = {"enable_thinking": ask.max_reasoning_tokens > 0}
        body = {
            "model": ask.model_name,
            "messages": [{"role": m.role, "content": m.content} for m in ask.messages],
            "stream": True,
            ("max_completion_tokens" if "max_tokens" in without else self.limit_name): limit,
            **{k: v for k, v in (settings | extras).items() if k not in without},
        }
        return HttpCall(
            path="/chat/completions", body=body, not_used=tuple(s for s in settings if s in without)
        )

    def enforces(self, schema: Mapping[str, Any], without: frozenset[str]) -> bool:
        return "response_format" not in without

    def read(self, piece: Mapping[str, Any], answer: Answer) -> str:
        if piece.get("error"):
            raise self._from_error(200, httpx.Headers(), piece)
        if isinstance(piece.get("model"), str):
            answer.model_version = piece["model"]
        self._read_usage(as_mapping(piece.get("usage")), answer)
        choices = piece.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        choice = as_mapping(choices[0])
        delta = as_mapping(choice.get("delta"))
        text = delta.get("content") or ""
        answer.text += text
        # llama.cpp and xAI say `reasoning_content`, and some other services say `reasoning`.
        steps = delta.get("reasoning_content") or delta.get("reasoning")
        if isinstance(steps, str):
            answer.reasoning += steps
        if name := choice.get("finish_reason"):
            answer.finish_name = short(name)
            if answer.finish is not Finish.REFUSED:
                answer.finish = _FINISH.get(name, Finish.BROKEN)
        if delta.get("refusal"):
            answer.finish = Finish.REFUSED
        return str(text)

    @staticmethod
    def _read_usage(usage: Mapping[str, Any], answer: Answer) -> None:
        put_in, got_out = number(usage.get("prompt_tokens")), number(usage.get("completion_tokens"))
        if put_in is None or got_out is None:
            return
        answer.input_tokens = put_in
        # xAI leaves the reasoning steps out of `completion_tokens`, but counts them in the total.
        total = number(usage.get("total_tokens")) or 0
        answer.output_tokens = max(got_out, total - put_in)
        details = as_mapping(usage.get("prompt_tokens_details"))
        answer.cached_input_tokens = min(number(details.get("cached_tokens")) or 0, put_in)

    def trouble(self, status: int, headers: httpx.Headers, body: Any) -> Trouble:
        return self._from_error(status, headers, body)

    @staticmethod
    def _from_error(status: int, headers: httpx.Headers, body: Any) -> Trouble:
        error = as_mapping(as_mapping(body).get("error"))
        code = (
            short(error.get("code"))
            or short(error.get("type"))
            or short(as_mapping(body).get("code"))  # where xAI puts it
        )
        param = str(error.get("param") or "")
        setting = next((s for s in _SETTINGS if param == s or param.startswith(f"{s}.")), "")
        if status == 200:  # an error inside a stream that began well
            inside = number(error.get("code"))
            status = inside if inside is not None and inside >= 400 else 500
        return trouble_from(status, headers, service_code=code, setting=setting)

    def count(self, ask: Ask) -> HttpCall | None:
        """The address stands beside `/v1`, so the path leads out of it."""
        if self.counts_with == "content":
            # The template of the model adds a few tokens to each message.
            text = "\n".join(f"<|{m.role}|>\n{m.content}\n<|end|>" for m in ask.messages)
            return HttpCall(path="/../tokenize", body={"content": text, "add_special": True})
        if self.counts_with == "messages":
            messages = [{"role": m.role, "content": m.content} for m in ask.messages]
            body = {"model": ask.model_name, "messages": messages}
            return HttpCall(path="/../tokenize", body=body)
        return None

    def read_count(self, body: Any) -> int:
        found = as_mapping(body)
        tokens = found.get("tokens")
        count = number(found.get("count"))
        if count is None and isinstance(tokens, list):
            count = len(tokens)
        if count is None:
            raise Trouble("answer_not_readable")
        return count

    @property
    def models_path(self) -> str:
        return "/models"

    def read_models(self, body: Any) -> list[str]:
        return [str(m["id"]) for m in as_mapping(body).get("data", []) if "id" in as_mapping(m)]


def embedding_call(model_name: str, texts: list[str]) -> HttpCall:
    return HttpCall(path="/embeddings", body={"model": model_name, "input": texts})


def read_embeddings(body: Any, wanted: int) -> tuple[list[tuple[float, ...]], str, int | None]:
    """The vectors in the order of the texts, the model that made them, and the tokens."""
    found = as_mapping(body)
    rows = found.get("data")
    vectors: dict[int, tuple[float, ...]] = {}
    for position, row in enumerate(rows if isinstance(rows, list) else []):
        numbers = as_mapping(row).get("embedding")
        if isinstance(numbers, list) and numbers:
            place = number(as_mapping(row).get("index"))
            vectors[position if place is None else place] = tuple(float(n) for n in numbers)
    if sorted(vectors) != list(range(wanted)) or len({len(v) for v in vectors.values()}) > 1:
        raise Trouble("answer_not_readable", may_retry=True)
    tokens = number(as_mapping(found.get("usage")).get("prompt_tokens"))
    return [vectors[i] for i in range(wanted)], str(found.get("model") or ""), tokens


def _format(schema: Mapping[str, Any]) -> dict[str, Any]:
    exact = schemas.exact(schema, all_required=True)
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "answer",
            "schema": exact if exact is not None else schema,
            "strict": exact is not None,
        },
    }

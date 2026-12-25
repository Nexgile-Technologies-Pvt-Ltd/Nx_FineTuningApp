"""Claude, through the Messages API.

Read on 2026-12-25:
https://platform.claude.com/docs/en/api/messages/create.md
https://platform.claude.com/docs/en/build-with-claude/streaming.md
https://platform.claude.com/docs/en/api/errors.md
https://platform.claude.com/docs/en/api/migration-2026-10-21

Two things that this API offers stay out on purpose:

* `fallbacks`. Another model would answer than the one that the licence gate allowed.
* `temperature`, `top_p` and `top_k`. This version of the API refuses them for every model.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from nx_engine.modules.llm import schemas
from nx_engine.modules.llm.services.common import as_mapping, number, short, trouble_from
from nx_engine.modules.llm.wire import Answer, Ask, Finish, HttpCall, Trouble

API_VERSION = "2026-10-21"

_FINISH = {
    "end_turn": Finish.DONE,
    "stop_sequence": Finish.DONE,
    "max_tokens": Finish.LENGTH,
    "model_context_window_exceeded": Finish.LENGTH,
    "refusal": Finish.REFUSED,
    "schema_enforcement_failed": Finish.NOT_IN_SCHEMA,
}

#: The HTTP status that an error inside a stream would have had.
_STATUS = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "timeout_error": 504,
    "overloaded_error": 529,
}


class AnthropicService:
    def headers(self, key: str) -> Mapping[str, str]:
        return {"x-api-key": key, "anthropic-version": API_VERSION}

    def ask(self, ask: Ask, without: frozenset[str]) -> HttpCall:
        body = self._question(ask, without)
        body |= {"max_tokens": ask.most_tokens, "stream": True}
        if ask.stop:
            body["stop_sequences"] = list(ask.stop)
        not_used = ["temperature"]
        not_used += [name for name in ("top_p", "seed") if getattr(ask, name) is not None]
        return HttpCall(path="/v1/messages", body=body, not_used=tuple(not_used))

    def enforces(self, schema: Mapping[str, Any], without: frozenset[str]) -> bool:
        return "response_format" not in without and schemas.exact(schema, limits=False) is not None

    @staticmethod
    def _question(ask: Ask, without: frozenset[str]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": ask.model_name,
            "messages": [{"role": m.role, "content": m.content} for m in ask.turns],
        }
        if ask.system:
            body["system"] = ask.system
        if ask.schema is not None and "response_format" not in without:
            exact = schemas.exact(ask.schema, limits=False)
            if exact is not None:
                body["output_config"] = {"format": {"type": "json_schema", "schema": exact}}
        return body

    def read(self, piece: Mapping[str, Any], answer: Answer) -> str:
        """New kinds of event may appear at any time, so unknown ones are passed over."""
        match piece.get("type"):
            case "message_start":
                message = as_mapping(piece.get("message"))
                answer.model_version = str(message.get("model") or "")
                self._read_usage(as_mapping(message.get("usage")), answer)
            case "content_block_delta":
                delta = as_mapping(piece.get("delta"))
                if delta.get("type") == "text_delta":
                    text = str(delta.get("text") or "")
                    answer.text += text
                    return text
                if delta.get("type") == "thinking_delta":
                    answer.reasoning += str(delta.get("thinking") or "")
            case "message_delta":
                if name := as_mapping(piece.get("delta")).get("stop_reason"):
                    answer.finish_name = short(name)
                    answer.finish = _FINISH.get(name, Finish.BROKEN)
                self._read_usage(as_mapping(piece.get("usage")), answer)
            case "error":
                error = as_mapping(piece.get("error"))
                raise self.trouble(
                    _STATUS.get(str(error.get("type")), 500), httpx.Headers(), dict(piece)
                )
        return ""

    @staticmethod
    def _read_usage(usage: Mapping[str, Any], answer: Answer) -> None:
        """`input_tokens` leaves out what was read from or written to the prompt cache, and the
        numbers in later events replace the earlier ones."""
        plain = number(usage.get("input_tokens"))
        if plain is not None:
            answer.cached_input_tokens = number(usage.get("cache_read_input_tokens")) or 0
            answer.cache_write_tokens = number(usage.get("cache_creation_input_tokens")) or 0
            answer.input_tokens = plain + answer.cached_input_tokens + answer.cache_write_tokens
        output = number(usage.get("output_tokens"))
        if output is not None and answer.finish is not None:
            answer.output_tokens = output

    def trouble(self, status: int, headers: httpx.Headers, body: Any) -> Trouble:
        error = as_mapping(as_mapping(body).get("error"))
        code = short(as_mapping(error.get("details")).get("error_code")) or short(error.get("type"))
        return trouble_from(status, headers, service_code=code)

    def count(self, ask: Ask) -> HttpCall | None:
        return HttpCall(path="/v1/messages/count_tokens", body=self._question(ask, frozenset()))

    def read_count(self, body: Any) -> int:
        count = number(as_mapping(body).get("input_tokens"))
        if count is None:
            raise Trouble("answer_not_readable")
        return count

    @property
    def models_path(self) -> str:
        return "/v1/models?limit=1000"

    def read_models(self, body: Any) -> list[str]:
        return [str(m["id"]) for m in as_mapping(body).get("data", []) if "id" in as_mapping(m)]

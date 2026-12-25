"""Gemini, through `generateContent`.

Google recommends its newer Interactions API for new work, and says that `generateContent`
"remains fully supported". This client keeps to `generateContent`: it needs nothing else, and
`store: false` keeps the questions out of the logs at Google.

Read on 2026-12-25:
https://ai.google.dev/api/generate-content
https://ai.google.dev/api/tokens/count-tokens
https://ai.google.dev/gemini-api/docs/generate-content/structured-output
https://ai.google.dev/gemini-api/docs/troubleshooting
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import httpx

from nx_engine.modules.llm.services.common import as_mapping, number, short, trouble_from
from nx_engine.modules.llm.wire import Answer, Ask, Finish, HttpCall, Trouble

_FINISH = {
    "STOP": Finish.DONE,
    "MAX_TOKENS": Finish.LENGTH,
    "CONTINUATION": Finish.LENGTH,
    "SAFETY": Finish.REFUSED,
    "RECITATION": Finish.REFUSED,
    "LANGUAGE": Finish.REFUSED,
    "BLOCKLIST": Finish.REFUSED,
    "PROHIBITED_CONTENT": Finish.REFUSED,
    "SPII": Finish.REFUSED,
    "ESCALATION": Finish.REFUSED,
}

_SECONDS = re.compile(r"(\d+(?:\.\d+)?)s")


class GoogleService:
    def headers(self, key: str) -> Mapping[str, str]:
        return {"x-goog-api-key": key}

    def ask(self, ask: Ask, without: frozenset[str]) -> HttpCall:
        config: dict[str, Any] = {"maxOutputTokens": ask.most_tokens}
        if ask.seed is not None:
            config["seed"] = ask.seed
        if ask.stop:
            config["stopSequences"] = list(ask.stop)
        if ask.schema is not None and self.enforces(ask.schema, without):
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = ask.schema
        # Gemini 3.6 Flash and newer models pass over `temperature` and `topP` without a word.
        not_used = ("temperature", "top_p") if ask.top_p is not None else ("temperature",)
        return HttpCall(
            path=f"/models/{ask.model_name}:streamGenerateContent?alt=sse",
            body=self._question(ask) | {"generationConfig": config, "store": False},
            not_used=not_used,
        )

    def enforces(self, schema: Mapping[str, Any], without: frozenset[str]) -> bool:
        return "response_format" not in without

    @staticmethod
    def _question(ask: Ask) -> dict[str, Any]:
        body: dict[str, Any] = {
            "contents": [
                {
                    "role": "model" if m.role == "assistant" else "user",
                    "parts": [{"text": m.content}],
                }
                for m in ask.turns
            ]
        }
        if ask.system:
            body["systemInstruction"] = {"parts": [{"text": ask.system}]}
        return body

    def read(self, piece: Mapping[str, Any], answer: Answer) -> str:
        if piece.get("error"):
            status = number(as_mapping(piece["error"]).get("code")) or 500
            raise self.trouble(status, httpx.Headers(), piece)
        if isinstance(piece.get("modelVersion"), str):
            answer.model_version = piece["modelVersion"]
        self._read_usage(as_mapping(piece.get("usageMetadata")), answer)
        if reason := as_mapping(piece.get("promptFeedback")).get("blockReason"):
            answer.finish, answer.finish_name = Finish.REFUSED, short(reason)
            return ""
        candidates = piece.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return ""
        candidate = as_mapping(candidates[0])
        text = ""
        parts = as_mapping(candidate.get("content")).get("parts")
        for part in map(as_mapping, parts if isinstance(parts, list) else []):
            if part.get("thought"):
                answer.reasoning += str(part.get("text") or "")
            else:
                text += str(part.get("text") or "")
        answer.text += text
        if name := candidate.get("finishReason"):
            answer.finish_name = short(name)
            answer.finish = _FINISH.get(name, Finish.BROKEN)
        return text

    @staticmethod
    def _read_usage(usage: Mapping[str, Any], answer: Answer) -> None:
        """Each piece repeats the numbers so far. Thinking is counted apart, and is paid too."""
        put_in = number(usage.get("promptTokenCount"))
        if put_in is None:
            return
        answer.input_tokens = put_in
        answer.cached_input_tokens = min(number(usage.get("cachedContentTokenCount")) or 0, put_in)
        shown = number(usage.get("candidatesTokenCount"))
        thought = number(usage.get("thoughtsTokenCount"))
        if shown is not None or thought is not None:
            answer.output_tokens = (shown or 0) + (thought or 0)

    def trouble(self, status: int, headers: httpx.Headers, body: Any) -> Trouble:
        error = as_mapping(as_mapping(body).get("error"))
        trouble = trouble_from(status, headers, service_code=short(error.get("status")))
        details = error.get("details")
        for detail in map(as_mapping, details if isinstance(details, list) else []):
            # google.rpc.RetryInfo, for example {"retryDelay": "35s"}
            if wait := _SECONDS.fullmatch(str(detail.get("retryDelay") or "")):
                trouble.wait_seconds = float(wait[1])
        return trouble

    def count(self, ask: Ask) -> HttpCall | None:
        question = {"model": f"models/{ask.model_name}"} | self._question(ask)
        path = f"/models/{ask.model_name}:countTokens"
        return HttpCall(path=path, body={"generateContentRequest": question})

    def read_count(self, body: Any) -> int:
        count = number(as_mapping(body).get("totalTokens"))
        if count is None:
            raise Trouble("answer_not_readable")
        return count

    @property
    def models_path(self) -> str:
        return "/models?pageSize=1000"

    def read_models(self, body: Any) -> list[str]:
        names = [str(as_mapping(m).get("name") or "") for m in as_mapping(body).get("models", [])]
        return [name.removeprefix("models/") for name in names if name]

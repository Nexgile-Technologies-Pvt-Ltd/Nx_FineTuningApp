"""Does a model that has just been loaded really answer, and how fast? Asked before any user
gets there."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from typing import Any

import httpx

from nx_engine.contracts.serving import Endpoint, StartFailedError

ANSWER_SECONDS = 120.0
"""How long the first answer may take (proposed). A processor is slow with the first words."""
SPEED_TOKENS = 128
"""How long the answer is that measures the speed (proposed)."""
_NEXT_STEP = "Check the files of this version, or train it again. The live version keeps running."


def check(client: Callable[[], httpx.Client], endpoint: Endpoint) -> None:
    """Ask one short question. This also warms the model up, so that the first user does not
    wait for it. Raises StartFailedError."""
    body = {
        "model": endpoint.model_name,
        "messages": [{"role": "user", "content": "Say hello."}],
        "max_tokens": 8,
        "temperature": 0,
        "logprobs": True,
    }
    # A question to our own server, before the version is live. Nobody reads the answer.
    url = f"{endpoint.base_url}/chat/completions"  # llm: a check of the server, not of the model
    headers = {"Authorization": f"Bearer {endpoint.api_key}"}
    try:
        with client() as http:
            answer = http.post(url, json=body, headers=headers, timeout=ANSWER_SECONDS)
    except httpx.TimeoutException:
        raise StartFailedError(
            f"The new version did not answer a short question within {ANSWER_SECONDS:.0f} seconds.",
            next_step=_NEXT_STEP,
        ) from None
    except httpx.HTTPError as error:
        raise StartFailedError(
            f"The new version did not answer ({type(error).__name__}).", next_step=_NEXT_STEP
        ) from None
    if answer.status_code != 200:
        raise StartFailedError(
            f"The new version answered a short question with the error {answer.status_code}.",
            next_step=_NEXT_STEP,
        )
    if not is_sound(answer.content):
        raise StartFailedError(
            "The new version calculates with broken numbers, so its answers are worthless.",
            next_step=_NEXT_STEP,
        )


def is_sound(answer: bytes) -> bool:
    """Weights with broken numbers still load, and then every probability is "not a number"."""
    try:
        choice: Any = json.loads(answer)["choices"][0]
        words = (choice.get("logprobs") or {}).get("content") or []
        chances = [word["logprob"] for word in words]
    except (ValueError, LookupError, TypeError, AttributeError):
        return False
    return all(isinstance(c, int | float) and math.isfinite(c) for c in chances)


def measure(client: Callable[[], httpx.Client], endpoint: Endpoint) -> float | None:
    """How many tokens of one answer it writes in a second. None when it cannot be said."""
    body = {
        "model": endpoint.model_name,
        "messages": [{"role": "user", "content": "Write a long text about a day at the sea."}],
        "max_tokens": SPEED_TOKENS,
        "temperature": 0,
        "ignore_eos": True,  # Both model servers know this. A short answer measures nothing.
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    url = f"{endpoint.base_url}/chat/completions"  # llm: a measurement of the server
    headers = {"Authorization": f"Bearer {endpoint.api_key}"}
    first = last = 0.0
    tokens = 0
    try:
        with (
            client() as http,
            http.stream("POST", url, json=body, headers=headers, timeout=ANSWER_SECONDS) as answer,
        ):
            for line in answer.iter_lines():
                if answer.status_code != 200:
                    return None
                if not line.startswith("data: {"):
                    continue
                part = json.loads(line.removeprefix("data: "))
                if usage := part.get("usage"):
                    tokens = int(usage["completion_tokens"])
                if any(choice.get("delta", {}).get("content") for choice in part["choices"]):
                    last = time.perf_counter()  # On Windows the other clock has steps of 16 ms.
                    first = first or last
    except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
        return None
    if tokens < 2 or last <= first:
        return None
    # The first token waits for the question to be read, so the clock starts with it.
    return round((tokens - 1) / (last - first), 1)

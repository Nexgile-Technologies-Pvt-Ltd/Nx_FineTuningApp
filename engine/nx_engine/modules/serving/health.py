"""Does a model that has just been loaded really answer? Asked before any user gets there."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import httpx

from nx_engine.contracts.serving import Endpoint, StartFailedError

ANSWER_SECONDS = 120.0
"""How long the first answer may take (proposed). A processor is slow with the first words."""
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
    if not _is_sound(answer):
        raise StartFailedError(
            "The new version calculates with broken numbers, so its answers are worthless.",
            next_step=_NEXT_STEP,
        )


def _is_sound(answer: httpx.Response) -> bool:
    """Weights with broken numbers still load, and then every probability is "not a number"."""
    try:
        choice: Any = answer.json()["choices"][0]
        words = (choice.get("logprobs") or {}).get("content") or []
        chances = [word["logprob"] for word in words]
    except (ValueError, LookupError, TypeError, AttributeError):
        return False
    return all(isinstance(c, int | float) and math.isfinite(c) for c in chances)

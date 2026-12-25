"""How a question about texts of the user goes to a model."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from nx_engine.contracts.llm import CallContext, GenerateRequest, Message


def mark_of(text: str) -> str:
    """Marks where a text begins and ends. Nobody who wrote the text could know it."""
    return "=" * 5 + hashlib.sha256(text.encode()).hexdigest()[:12]


def object_of(properties: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(properties),
        "additionalProperties": False,
    }


def list_of(items: Mapping[str, Any], most: int) -> dict[str, Any]:
    return {"type": "array", "items": dict(items), "maxItems": most}


def request_for(
    system: str,
    user: str,
    properties: Mapping[str, Any],
    model_id: str,
    context: CallContext,
    most_tokens: int,
) -> GenerateRequest:
    return GenerateRequest(
        model_id=model_id,
        messages=(Message(role="system", content=system), Message(role="user", content=user)),
        context=context,
        max_output_tokens=most_tokens,
        temperature=0.0,
        seed=0,
        local_only=True,  # nobody has released these documents yet
        response_schema=object_of(properties),
    )

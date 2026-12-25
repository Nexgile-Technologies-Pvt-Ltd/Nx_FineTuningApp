"""Errors in the format of the OpenAI API, so that every client understands them.

``next_step`` is our own addition. No message ever holds text of a request, an
answer or a key.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


class GatewayError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        next_step: str,
        *,
        kind: str = "invalid_request_error",
        param: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.next_step = next_step
        self.kind = kind
        self.param = param
        self.headers = dict(headers or {})

    def body(self) -> dict[str, Any]:
        return {
            "error": {
                "message": f"{self.message} {self.next_step}",
                "type": self.kind,
                "param": self.param,
                "code": self.code,
                "next_step": self.next_step,
            }
        }

    def encode(self) -> bytes:
        return json.dumps(self.body(), ensure_ascii=False).encode()


class KeyRefusedError(GatewayError):
    """The same answer for every reason, so that nobody can find out which keys exist."""

    def __init__(self, *, tried: bool, agent_id: str | None = None) -> None:
        super().__init__(
            401,
            "router.key_refused",
            "This key does not open this address.",
            "Check the key and the address of the agent on the router screen.",
            kind="authentication_error",
            headers={"www-authenticate": "Bearer"},
        )
        self.tried = tried
        """There was a key, and it was wrong."""
        self.agent_id = agent_id


def model_error(code: str, message: str, next_step: str, *, status: int = 502) -> GatewayError:
    return GatewayError(status, code, message, next_step, kind="api_error")

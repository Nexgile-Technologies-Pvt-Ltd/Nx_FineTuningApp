"""Starts vLLM with every route closed that our controller does not need (SRV-3).

Run by the Python of the pack: `python -I serve_vllm.py serve <folder> ...`.

vLLM asks for its key only below `/v1`. Among the routes without a key are `/pause` and
`/update_weights` (https://docs.vllm.ai/en/v0.35.0/usage/security.html). So this file puts a
guard of our own in front of all routes, with the documented switch `--middleware`.
"""

import os
import secrets
import sys
from pathlib import Path
from typing import Any

KEY = "VLLM_API_KEY"
WITHOUT_KEY = {("GET", "/health")}
WITH_KEY = {
    ("GET", "/v1/models"),
    ("POST", "/v1/chat/completions"),  # llm: the list of the guard, makes no call
    ("POST", "/v1/completions"),  # llm: the list of the guard, makes no call
    ("POST", "/v1/embeddings"),  # llm: the list of the guard, makes no call
    ("POST", "/tokenize"),
    # Only the controller has the key, and the door never passes these two on.
    ("POST", "/v1/load_lora_adapter"),
    ("POST", "/v1/unload_lora_adapter"),
}


class Closed:
    """An ASGI middleware: 404 for what is closed, 401 without the key."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.expected = f"Bearer {os.environ[KEY]}".encode()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            return
        route = (scope["method"], scope["path"])
        given = dict(scope["headers"]).get(b"authorization", b"")
        if route in WITHOUT_KEY:
            status = 200
        elif route not in WITH_KEY:
            status = 404
        else:
            status = 200 if secrets.compare_digest(given, self.expected) else 401
        if status == 200:
            await self.app(scope, receive, send)
            return
        body = b'{"error": {"message": "This route is closed.", "type": "permission_error"}}'
        headers = [(b"content-type", b"application/json"), (b"content-length", b"%d" % len(body))]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})


if __name__ == "__main__":
    # Python leaves this folder out with `-I`. vLLM looks for the guard by its name.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from vllm.entrypoints.cli.main import main  # type: ignore[import-not-found]  # llm: starts the server

    sys.argv = ["vllm", *sys.argv[1:], "--middleware", "serve_vllm.Closed"]
    sys.exit(main())

"""Requests that name a folder or a file on the computer where the engine runs.

In the desktop app that is the user's own computer. On the team server it is the server, where the
files of every project lie, so only people who manage the whole server may name a place there.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, MutableSequence
from typing import Any, Final

from starlette.types import Message, Receive

from nx_engine.contracts.security import RightRequiredError
from nx_engine.modules.security.identity.rights import API

LOCAL_SOURCES: Final = frozenset({"local_folder"})
"""The kinds of sources that read a folder of the computer."""
LARGEST: Final = 1024 * 1024
"""Bytes. These requests are short, and a longer one is refused."""


def _has(field: str) -> Callable[[Mapping[str, Any]], bool]:
    return lambda body: bool(body.get(field))


NAMED: Final[Mapping[str, Callable[[Mapping[str, Any]], bool]]] = {
    f"POST {API}catalogue/models/{{model_id}}/files/load": _has("folder"),
    f"PUT {API}projects/{{project_id}}": _has("data_folder"),
    f"POST {API}sources/connections": lambda body: body.get("kind") in LOCAL_SOURCES,
}
"""For routes that people without the whole server may call, whether the request names a place.
`tests/test_rights.py` looks for new ones."""


async def refuse_places(route: str, receive: Receive) -> Receive:
    """Reads the request, and gives a `receive` that hands it out again.
    Raises RightRequiredError when it names a place on the server."""
    messages: MutableSequence[Message] = []
    body = b""
    while True:
        message = await receive()
        messages.append(message)
        body += message.get("body", b"")
        if len(body) > LARGEST:
            raise RightRequiredError("This request is too long.")
        if message["type"] != "http.request" or not message.get("more_body"):
            break
    try:
        read = json.loads(body)
    except (ValueError, RecursionError):
        read = None  # the route says what is wrong with it
    if isinstance(read, dict) and NAMED[route](read):
        raise RightRequiredError(
            "This names a folder on the server. Only an Admin with that role for every project may do this.",
            next_step="Upload the files instead, or connect a source that is not a folder.",
        )

    async def again() -> Message:
        return messages.pop(0) if messages else await receive()

    return again

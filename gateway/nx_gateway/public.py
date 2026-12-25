"""The address that agents call."""

from __future__ import annotations

import json
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

from nx_gateway.errors import GatewayError
from nx_gateway.ids import new_id
from nx_gateway.proxy import AUTO, OPERATIONS, Exchange, Message, Receive, Reply, Send, caller_of
from nx_gateway.runtime import Runtime
from nx_gateway.timing import Stopwatch

_OWN_NAMES = ("127.0.0.1", "localhost", "::1")


class PublicApp:
    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime

    async def __call__(self, scope: Message, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            raise RuntimeError("Only HTTP is spoken here.")
        send = self._say_goodbye(send)
        reply = Reply(send, new_id(), Stopwatch(), self.runtime.masker)
        try:
            self._check_caller(scope)
            await self._route(scope, receive, send, reply)
        except GatewayError as error:
            await reply.error(error)

    def _say_goodbye(self, send: Send) -> Send:
        """When another gateway takes over, each answer asks its caller to connect anew."""

        async def pass_on(message: Message) -> None:
            if self.runtime.is_leaving and message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], (b"connection", b"close")]
            await send(message)

        return pass_on

    async def _route(self, scope: Message, receive: Receive, send: Send, reply: Reply) -> None:
        path, method = str(scope["path"]), str(scope["method"])
        if path == "/health":
            await _json(reply, {"status": "ok"})
            return
        parts = path.split("/", 4)
        if len(parts) != 5 or parts[1] != "agents" or parts[3] != "v1":
            raise _unknown_path()
        slug, operation = parts[2], parts[4]
        if operation in OPERATIONS:
            if method != "POST":
                raise _wrong_method("POST")
            await Exchange(self.runtime, operation, scope, receive, send).run(slug)
        elif operation == "models" or operation.startswith("models/"):
            if method != "GET":
                raise _wrong_method("GET")
            authorization = _header(scope, b"authorization")
            await self.runtime.let_in(slug, authorization, caller_of(scope))
            await self._models(operation.removeprefix("models").removeprefix("/"), reply)
        else:
            raise _unknown_path()

    async def _models(self, name: str, reply: Reply) -> None:
        models = [{"id": AUTO, "object": "model", "created": 0, "owned_by": "nx"}]
        if not name:
            await _json(reply, {"object": "list", "data": models})
            return
        for model in models:
            if model["id"] == name:
                await _json(reply, model)
                return
        raise GatewayError(
            404,
            "router.model_unknown",
            "There is no model with this name at this address.",
            f"Use the model name “{AUTO}”.",
        )

    def _check_caller(self, scope: Message) -> None:
        """Only this computer may ask, unless the network access is on.

        The port is closed for others then. This check also holds for a connection that
        was open when somebody turned the access off.

        A web page can point a name of its own at this computer. Such a request carries
        the name of the page, and so it is refused too."""
        if self.runtime.settings.listen.network_access:
            return
        if not is_this_computer(caller_of(scope)):
            raise GatewayError(
                403,
                "router.network_access_off",
                "The gateway only answers programs on its own computer.",
                "Ask the person at that computer to turn on network access on the router screen.",
                kind="permission_error",
            )
        try:
            name = urlsplit("//" + (_header(scope, b"host") or "")).hostname
        except ValueError:
            name = None
        if name not in _OWN_NAMES:
            raise GatewayError(
                403,
                "router.host_not_allowed",
                "This address only works on this computer.",
                "Use the address of the agent as the router screen shows it.",
                kind="permission_error",
            )


def is_this_computer(address: str) -> bool:
    try:
        return ip_address(address).is_loopback
    except ValueError:
        return False


def _header(scope: Message, name: bytes) -> str | None:
    for key, value in scope["headers"]:
        if key == name:
            return str(value.decode("latin-1"))
    return None


async def _json(reply: Reply, body: dict[str, Any]) -> None:
    await reply.whole(200, json.dumps(body).encode(), {"content-type": "application/json"})


def _unknown_path() -> GatewayError:
    return GatewayError(
        404,
        "router.path_unknown",
        "The gateway does not offer this path.",
        "It offers chat/completions, embeddings and models below the address of an agent.",
    )


def _wrong_method(allowed: str) -> GatewayError:
    return GatewayError(
        405,
        "router.method_not_allowed",
        "This path does not take this kind of request.",
        f"Use {allowed}.",
        headers={"allow": allowed},
    )

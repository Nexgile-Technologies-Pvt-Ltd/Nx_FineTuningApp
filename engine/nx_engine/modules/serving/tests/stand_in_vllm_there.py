"""Stands in for the package `vllm` in a pod. `serve_vllm.py` starts it, with its guard in front
of it, as it does with the real one. It says the words that are in the weights that it loads.

A question "count to 5" gets five pieces. "how was it started" gets the arguments."""

import argparse
import asyncio
import json
import os
import sys
import time
from importlib import import_module
from pathlib import Path
from typing import Any

HEAD = 65536


def words_of(folder: str) -> str:
    file = next(Path(folder).glob("*.safetensors"))
    return file.read_text(encoding="utf-8", errors="replace").partition(" says: ")[2]


class Model:
    """An ASGI app with the few routes that matter here."""

    def __init__(self, says: dict[str, str], arguments: list[str]) -> None:
        self.says, self.arguments = says, arguments

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        headers = dict(scope["headers"])
        if scope["path"] == "/health":
            await self.answer(send, 200, {})
            return
        # The real one looks for its key too.
        if headers.get(b"authorization") != f"Bearer {os.environ['VLLM_API_KEY']}".encode():
            await self.answer(send, 401, {"error": "Unauthorized"})
            return
        body = json.loads((await receive())["body"])
        if scope["path"] != "/v1/chat/completions" or body["model"] not in self.says:
            await self.answer(send, 404, {"error": {"message": f"no {body.get('model')} here"}})
            return
        text = body["messages"][-1]["content"]
        if text == "how was it started":
            await self.say(send, json.dumps(self.arguments))
        elif text.startswith("count to"):
            await self.count(send, int(text.split()[-1]))
        else:
            await self.say(send, self.says[body["model"]])

    async def say(self, send: Any, text: str) -> None:
        words = {"content": [{"token": "a", "logprob": -0.1}]}
        message = {"role": "assistant", "content": text}
        await self.answer(send, 200, {"choices": [{"message": message, "logprobs": words}]})

    async def count(self, send: Any, last: int) -> None:
        headers = [(b"content-type", b"text/event-stream")]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        for number in range(1, last + 1):
            piece = {"at": time.time(), "choices": [{"delta": {"content": f"{number} "}}]}
            line = f"data: {json.dumps(piece)}\n\n".encode()
            await send({"type": "http.response.body", "body": line, "more_body": True})
            await asyncio.sleep(0.2)
        await send({"type": "http.response.body", "body": b"data: [DONE]\n\n", "more_body": False})

    async def answer(self, send: Any, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        headers = [(b"content-type", b"application/json")]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": data, "more_body": False})


async def serve(app: Any, host: str, port: int) -> None:
    async def one(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """One request for each connection, which is enough here."""
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
            method, path, _ = head[0].split(" ")
            pairs = [line.split(": ", 1) for line in head[1:] if line]
            headers = [(k.lower().encode(), v.encode("latin-1")) for k, v in pairs]
            length = int(dict(headers).get(b"content-length", b"0"))
            content = await reader.readexactly(length) if length else b""

            async def receive() -> Any:
                return {"type": "http.request", "body": content, "more_body": False}

            async def send(message: Any) -> None:
                if message["type"] == "http.response.start":
                    lines = [f"HTTP/1.1 {message['status']} Made-up", "Connection: close"]
                    lines += [f"{k.decode()}: {v.decode()}" for k, v in message["headers"]]
                    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
                else:
                    writer.write(message["body"])
                await writer.drain()

            scope = {"type": "http", "method": method, "path": path, "headers": headers}
            await app(scope, receive, send)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(one, host, port, limit=HEAD)
    async with server:
        await server.serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("way")
    parser.add_argument("model")
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--served-model-name", required=True)
    parser.add_argument("--lora-modules", nargs="*", default=[])
    parser.add_argument("--middleware", required=True)
    options, _ = parser.parse_known_args()
    says = {options.served_model_name: words_of(options.model)}
    says |= {name: words_of(path) for name, path in (m.split("=") for m in options.lora_modules)}
    module, _, name = options.middleware.rpartition(".")
    guard = getattr(import_module(module), name)
    asyncio.run(serve(guard(Model(says, sys.argv[1:])), options.host, options.port))
    return 0

"""The world outside of the computer in `connection.scenario.ts`. MADE UP: one address that leads nowhere else.

The engine of this scenario has no network, see `engine.py`. A cable gives it one with a single address, 198.51.100.7,
which is reserved for examples (RFC 5737). Two servers answer there:

- a place that offers a model, as Hugging Face does. It is slow, so that a download has a middle
- a model that writes questions and answers as OpenAI's Chat Completions do

When the cable is cut, the address is gone, and the kernel finds no way to it: “Network is unreachable”.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from nx_engine.modules import catalogue

# The engine of an installer carries no tests. Then the stand-in comes from this repository.
catalogue.__path__.append(str(Path(__file__).parents[3] / "engine/nx_engine/modules/catalogue"))

from nx_engine.modules.catalogue.tests.sample_hub import (  # noqa: E402
    SampleHub,
    safetensors,
    sample_model,
)

ADDRESS = "198.51.100.7"
REPOSITORY = "sample/large"
MODEL = "sample-writer"

MODEL_BYTES = 24_000_000
SPEED = 3_000_000
"""Bytes in a second. The download takes about eight seconds."""

SECONDS = 5
"""The writer thinks this long about each answer, so that the network can go in the middle of one."""

# man 7 netdevice
SET_ADDRESS, SET_MASK, SET_FLAGS, UP = 0x8916, 0x891C, 0x8914, 0x1
DOOR = b"lo:1"
"""A second address of the only network device that a fresh network has."""


def ioctl(request: int, device: bytes, value: bytes) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as any_socket:
        fcntl.ioctl(any_socket, request, struct.pack("16s24s", device, value))  # type: ignore[attr-defined]  # This program runs only on Linux.


def _address(text: str) -> bytes:
    return struct.pack("HH4s", socket.AF_INET, 0, socket.inet_aton(text))


def plug_in() -> None:
    ioctl(SET_ADDRESS, DOOR, _address(ADDRESS))
    ioctl(SET_MASK, DOOR, _address("255.255.255.255"))


def cut() -> None:
    ioctl(SET_FLAGS, DOOR, struct.pack("h", 0))


class Outside:
    def __init__(self) -> None:
        plug_in()
        self.hub = SampleHub()
        weights = safetensors({"embed": (64, 8), "head": (64, 8), "rest": (MODEL_BYTES // 4,)})
        self.commit = self.hub.publish(REPOSITORY, sample_model(model__safetensors=weights))
        self._relay = socket.create_server((ADDRESS, 0))
        threading.Thread(target=self._pass_on, daemon=True).start()
        self.writer = Writer((ADDRESS, 0), Answers)
        threading.Thread(target=self.writer.serve_forever, args=(0.05,), daemon=True).start()

    def tell(self, file: Path) -> None:
        about = {
            "hub": f"http://{ADDRESS}:{self._relay.getsockname()[1]}",
            "repository": REPOSITORY,
            "commit": self.commit,
            "writer": f"http://{ADDRESS}:{self.writer.server_address[1]}/v1",
            "clock": "NX_CLOCK" in os.environ,
        }
        file.write_text(json.dumps(about), "utf-8")

    def cut(self) -> None:
        """When a network goes away, an open connection may end at once, or wait for an answer that never comes. The
        writer plays the first way, and the download the second."""
        self.writer.drop()
        cut()

    def _pass_on(self) -> None:
        while True:
            caller, _ = self._relay.accept()
            there = socket.create_connection(("127.0.0.1", self.hub.port))
            for one, other, speed in ((caller, there, None), (there, caller, SPEED)):
                threading.Thread(target=copy, args=(one, other, speed), daemon=True).start()


def copy(source: socket.socket, target: socket.socket, speed: int | None) -> None:
    try:
        while part := source.recv(1 << 16):
            target.sendall(part)
            if speed:
                time.sleep(len(part) / speed)
        target.shutdown(socket.SHUT_WR)
    except OSError:  # One of the two has gone.
        source.close()
        target.close()


class Writer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *place: Any) -> None:
        super().__init__(*place)
        self._open: set[socket.socket] = set()

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        self._open.add(request)
        super().process_request_thread(request, client_address)
        self._open.discard(request)

    def handle_error(self, *_: object) -> None:
        """A connection that was cut is no news here."""

    def drop(self) -> None:
        for one in list(self._open):
            one.shutdown(socket.SHUT_RDWR)


class Answers(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_: object) -> None:
        pass

    def do_GET(self) -> None:
        self._send("application/json", json.dumps({"data": [{"id": MODEL}]}))

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["content-length"])))
        time.sleep(SECONDS)
        # The passage stands between two marks, see `fenced` in `datasets/prompts.py`.
        text = asked["messages"][-1]["content"]
        passage = re.split(r"\[passage [^]]*\]\n", text)[-1].split("\n[")[0].strip()
        pair = {"kind": "fact", "question": f"SAMPLE: {passage[:60]}?", "answer": passage}
        content = json.dumps({"pairs": [pair]})
        pieces: list[dict[str, object]] = [
            {"choices": [{"index": 0, "delta": {"content": content}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 10}},
        ]
        lines = [json.dumps({"id": "sample", "model": MODEL, **piece}) for piece in pieces]
        self._send("text/event-stream", "".join(f"data: {it}\n\n" for it in [*lines, "[DONE]"]))

    def _send(self, kind: str, text: str) -> None:
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

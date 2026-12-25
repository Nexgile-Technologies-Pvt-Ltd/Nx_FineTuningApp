"""A made-up model server and made-up agents, for the test of an upgrade under steady traffic. Runs inside the image.

    python traffic.py model
    python traffic.py agents <address> <key> <seconds of a long answer>

The agents never try again, so every request that the server drops is counted. Many real ones would hide it.
They stop when the file `/tmp/stop` appears, end what they have begun, and print one line of JSON.
"""

from __future__ import annotations

import http.client
import json
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

WORDS = 20
STOP = Path("/tmp/stop")
"""In a pod of its own."""


class Model(BaseHTTPRequestHandler):
    """Answers at once, or one word after the other over the time that the question names."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if not asked.get("stream"):
            choice = {"index": 0, "message": {"role": "assistant", "content": "Yes"}}
            self._say({"id": "x", "choices": [{**choice, "finish_reason": "stop"}]})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        seconds = float(asked["messages"][0]["content"])
        for number in range(WORDS):
            reason = "stop" if number == WORDS - 1 else None
            choice = {
                "index": 0,
                "delta": {"content": f"{number} "},
                "finish_reason": reason,
            }
            self._event(json.dumps({"id": "x", "choices": [choice]}))
            time.sleep(seconds / WORDS)
        self._event("[DONE]")
        self.close_connection = True

    def _say(self, body: dict[str, Any]) -> None:
        content = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _event(self, data: str) -> None:
        self.wfile.write(f"data: {data}\n\n".encode())
        self.wfile.flush()

    def log_message(self, format: str, *args: Any) -> None:
        """Say nothing."""


class Agents:
    """Some ask short questions on one connection, some on a new one each time, and some for a long answer."""

    def __init__(self, address: str, key: str, seconds: str) -> None:
        self._place = urlsplit(address)
        self._key, self._seconds = key, seconds
        self._lock = threading.Lock()
        self.done = {"short": 0, "long": 0}
        self.lost: list[dict[str, Any]] = []
        self.slowest = 0.0

    def run(self) -> None:
        ways = [(self._short, True)] * 4 + [(self._short, False)] * 2 + [(self._long, False)] * 6
        threads = []
        for number, (way, keeps) in enumerate(ways):
            threads.append(threading.Thread(target=self._go_on, args=(way, keeps)))
            threads[-1].start()
            time.sleep(0.05 * number)  # So that the long answers do not all end together.
        for thread in threads:
            thread.join()

    def _go_on(self, way: Any, keeps: bool) -> None:
        connection = None
        while not STOP.exists():
            connection = connection or http.client.HTTPConnection(
                self._place.hostname or "", self._place.port, timeout=60
            )
            kind = "long" if way == self._long else "short"
            began = time.monotonic()
            try:
                way(connection)
            except (OSError, http.client.HTTPException, ValueError) as error:
                with self._lock:
                    now = time.strftime("%H:%M:%S")
                    self.lost.append({"at": now, "kind": kind, "why": repr(error)[:300]})
                connection.close()
            else:
                with self._lock:
                    self.done[kind] += 1
                    if kind == "short":
                        self.slowest = max(self.slowest, time.monotonic() - began)
            if not keeps:
                connection.close()
                connection = None
            time.sleep(0.05)

    def _ask(
        self, connection: http.client.HTTPConnection, body: dict[str, Any]
    ) -> http.client.HTTPResponse:
        head = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        path = f"{self._place.path}/chat/completions"
        connection.request("POST", path, json.dumps({"model": "auto", **body}), head)
        answer = connection.getresponse()
        if answer.status != 200:
            raise ValueError(f"{answer.status} {answer.read(300)!r}")
        return answer

    def _short(self, connection: http.client.HTTPConnection) -> None:
        said = json.loads(
            self._ask(
                connection, {"messages": [{"role": "user", "content": "Is this made up?"}]}
            ).read()
        )
        if said["choices"][0]["message"]["content"] != "Yes":
            raise ValueError(str(said))

    def _long(self, connection: http.client.HTTPConnection) -> None:
        question = {"messages": [{"role": "user", "content": self._seconds}], "stream": True}
        lines = [line.strip() for line in self._ask(connection, question) if line.strip()]
        words = [json.loads(line[6:]) for line in lines[:-1]]
        text = "".join(
            choice["delta"].get("content") or "" for word in words for choice in word["choices"]
        )
        if lines[-1] != b"data: [DONE]" or len(text.split()) != WORDS:
            raise ValueError(f"the answer broke off after {len(lines)} lines")


def main() -> None:
    """Be the model or the agents."""
    if sys.argv[1] == "model":
        server = ThreadingHTTPServer(("", 9000), Model)
        encrypted = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        encrypted.load_cert_chain("/certs/tls.crt", "/certs/tls.key")
        server.socket = encrypted.wrap_socket(server.socket, server_side=True)
        server.serve_forever()
    agents = Agents(*sys.argv[2:5])
    agents.run()
    print(
        json.dumps({"done": agents.done, "lost": agents.lost, "slowest": round(agents.slowest, 3)}),
        flush=True,
    )


if __name__ == "__main__":
    main()

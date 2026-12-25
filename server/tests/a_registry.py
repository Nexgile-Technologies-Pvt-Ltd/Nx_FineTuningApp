"""A registry for tests that keeps everything in memory. It asks for a sign-in as Docker Hub and Harbor do."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SIGN_IN = "nx:made-up"


class ARegistry(ThreadingHTTPServer):
    """`tokens`: people get a token for each image. Otherwise a name and a password are enough."""

    def __init__(self, *, tokens: bool = True, limit: int | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.tokens, self.limit = tokens, limit
        self.blobs: dict[str, bytes] = {}
        self.manifests: dict[tuple[str, str], bytes] = {}
        self.sent: list[str] = []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def address(self) -> str:
        """Such as `127.0.0.1:40123`."""
        return f"127.0.0.1:{self.server_port}"


class _Handler(BaseHTTPRequestHandler):
    server: ARegistry
    protocol_version = "HTTP/1.1"

    def log_message(self, *_: Any) -> None:
        pass

    def _answer(self, status: int, content: bytes = b"", **head: str) -> None:
        self.send_response(status)
        for name, value in head.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def _knows(self) -> bool:
        basic = "Basic " + base64.b64encode(SIGN_IN.encode()).decode()
        given = self.headers.get("Authorization")
        if self.path.startswith("/token"):
            if given == basic:
                self._answer(200, json.dumps({"token": "for " + self.path}).encode())
            else:
                self._answer(401)
            return False
        if self.server.tokens:
            name = self.path.split("/v2/")[1].rpartition("/blobs/")[0]
            name = name or self.path.split("/v2/")[1].rpartition("/manifests/")[0]
            scope = f"repository%3A{name.replace('/', '%2F')}%3Apull%2Cpush"
            good = (given or "").startswith("Bearer for ") and (not name or scope in (given or ""))
            asks = f'Bearer realm="http://{self.server.address}/token",service="made-up"'
        else:
            good, asks = given == basic, 'Basic realm="made-up"'
        if not good:
            self._answer(401, WWW_Authenticate=asks)
        return good

    def do_GET(self) -> None:
        if self._knows():
            self._answer(200, b"{}")

    def do_HEAD(self) -> None:
        if self._knows():
            self._answer(200 if self.path.rpartition("/")[2] in self.server.blobs else 404)

    def do_POST(self) -> None:
        if self._knows():
            self._answer(202, Location=f"{self.path}made-up-upload?state=1")

    def do_PUT(self) -> None:
        content = self.rfile.read(int(self.headers["Content-Length"]))
        if not self._knows():
            return
        if self.server.limit and len(content) > self.server.limit:
            self._answer(413)
            return
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        if "/blobs/uploads/" in self.path:
            right = self.path.endswith("?state=1&digest=" + digest.replace(":", "%3A"))
            if right:
                self.server.blobs[digest] = content
                self.server.sent.append(digest)
        else:
            repository, _, tag = self.path.removeprefix("/v2/").partition("/manifests/")
            data = json.loads(content)
            needs = [it["digest"] for it in (data.get("config"), *data.get("layers", ())) if it]
            right = all(it in self.server.blobs for it in needs)
            self.server.manifests[repository, tag] = content
        self._answer(
            201 if right else 400, b"" if right else b"made-up registry: a file is missing"
        )

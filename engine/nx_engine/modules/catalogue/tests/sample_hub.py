"""A stand-in for Hugging Face: a real HTTP server on this computer with small, made-up models.

EVERY MODEL IN THIS FILE IS MADE UP. The weights are zeros, and nothing here can answer a question.
"""

from __future__ import annotations

import hashlib
import json
import ssl
import struct
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from nx_engine.contracts.security import EgressPurpose
from nx_engine.fakes.security import FakeEgress, FakeSecurity

CONFIG = {
    "architectures": ["Qwen3ForCausalLM"],
    "model_type": "qwen3",
    "hidden_size": 8,
    "intermediate_size": 16,
    "max_position_embeddings": 4096,
    "num_attention_heads": 2,
    "num_hidden_layers": 2,
    "num_key_value_heads": 1,
    "vocab_size": 64,
}
TOKENIZER = {"model": {"type": "BPE", "vocab": {"a": 0, "b": 1}}, "added_tokens": [{"id": 2}]}
TEMPLATE = "{% for message in messages %}{{ message['content'] }}{% endfor %}"
CARD = "---\nlicense: apache-2.0\n---\n# Sample model\n\nMade up for tests.\n"
PICKLE = b"\x80\x04\x95\x05\x00\x00\x00\x00\x00\x00\x00\x8c\x01a\x94."
"""A real pickle file that holds the letter “a”, and nothing that could run."""


def safetensors(tensors: Mapping[str, tuple[int, ...]], fill: int = 0) -> bytes:
    """A valid file with tensors of the type F32."""
    header, end = {}, 0
    for name, shape in tensors.items():
        size = 4
        for length in shape:
            size *= length
        header[name] = {"dtype": "F32", "shape": list(shape), "data_offsets": [end, end + size]}
        end += size
    raw = json.dumps(header).encode()
    return struct.pack("<Q", len(raw)) + raw + bytes([fill]) * end


def as_json(value: Any) -> bytes:
    return json.dumps(value).encode()


def sample_model(**changes: bytes | None) -> dict[str, bytes]:
    """The files of a complete small model. Give None to leave a file out, and write a name with
    `__` for a dot and `___` for a slash."""
    files: dict[str, bytes] = {
        "README.md": CARD.encode(),
        "config.json": as_json(CONFIG),
        "tokenizer.json": as_json(TOKENIZER),
        "tokenizer_config.json": as_json({"tokenizer_class": "PreTrainedTokenizerFast"}),
        "chat_template.jinja": TEMPLATE.encode(),
        "model.safetensors": safetensors({"embed": (64, 8), "head": (64, 8)}),
    }
    for name, content in changes.items():
        name = name.replace("___", "/").replace("__", ".")
        if content is None:
            files.pop(name)
        else:
            files[name] = content
    return files


def write(folder: Path, files: Mapping[str, bytes]) -> Path:
    for name, content in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(content)
    return folder


@dataclass
class SampleRepository:
    versions: dict[str, dict[str, bytes]] = field(default_factory=dict)
    """The files of each commit."""

    main: str = ""
    gated: bool = False
    private: bool = False
    """Hugging Face answers for a private model as if it did not exist."""

    def publish(self, files: Mapping[str, bytes]) -> str:
        whole = hashlib.sha256()
        for name, content in sorted(files.items()):
            whole.update(name.encode() + content)
        self.main = whole.hexdigest()[:40]
        self.versions[self.main] = dict(files)
        return self.main


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    range: str | None
    token: str | None


class QuickServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        """Without the name of this computer, which a Mac can look for half a minute."""
        TCPServer.server_bind(self)


class SampleHub:
    """`repositories` holds what it offers. The other fields make it behave badly."""

    TOKEN = "hf_sample_token_for_tests"

    def __init__(self, *, certificate: ssl.SSLContext | None = None) -> None:
        self.repositories: dict[str, SampleRepository] = {}
        self.requests: list[Request] = []
        self.with_digests = True
        """Some mirrors list the files without size and digest."""

        self.break_at: dict[str, list[int]] = {}
        """Close the connection once this many bytes of a file were sent, one for each request."""

        self.instead: dict[str, bytes] = {}
        """Send another content than the one that the list describes."""

        self.busy = 0
        """Answer this many requests with 429."""

        self.whole_only = False
        """Ignore `Range`, as simple servers do."""

        self.large_files_at: str | None = None
        """Send large files from another host, as Hugging Face does."""

        self.gate = threading.Event()
        """Files wait for this, so that a test can look at a running download."""
        self.gate.set()

        self._server = QuickServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        if certificate:
            self._server.socket = certificate.wrap_socket(self._server.socket, server_side=True)
        self.port = self._server.server_address[1]
        self.url = f"{'https' if certificate else 'http'}://127.0.0.1:{self.port}"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def publish(self, name: str, files: Mapping[str, bytes]) -> str:
        """Offer a new version, and return its commit."""
        return self.repositories.setdefault(name, SampleRepository()).publish(files)

    def close(self) -> None:
        self.gate.set()
        self._server.shutdown()
        self._server.server_close()

    def asked_for(self, file: str) -> list[Request]:
        return [r for r in self.requests if r.method == "GET" and r.path.endswith(f"/{file}")]

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        hub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                hub._answer(self)

            do_HEAD = do_GET

            def log_message(self, *_: object) -> None:
                pass

        return Handler

    def _answer(self, http: BaseHTTPRequestHandler) -> None:
        path = unquote(urlsplit(http.path).path)
        token = (http.headers.get("authorization") or "").removeprefix("Bearer ") or None
        self.requests.append(Request(http.command, path, http.headers.get("range"), token))
        if self.busy:
            self.busy -= 1
            return _send(http, 429, b"", {"RateLimit": '"api";r=0;t=1'})
        if path.startswith("/api/models/"):
            return self._describe(http, path.removeprefix("/api/models/"), token)
        name, _, rest = path.removeprefix("/large").strip("/").partition("/resolve/")
        commit, _, file = rest.partition("/")
        repository = self.repositories.get(name)
        if repository is None or (repository.private and token != self.TOKEN):
            return _send(http, 401, b"", {"X-Error-Code": "RepoNotFound"})
        if repository.gated and token != self.TOKEN and not path.startswith("/large"):
            return _send(http, 401, b"", {"X-Error-Code": "GatedRepo"})
        content = repository.versions.get(commit, {}).get(file)
        if content is None:
            return _send(http, 404, b"", {"X-Error-Code": "EntryNotFound"})
        if self.large_files_at and file.endswith(".safetensors") and not path.startswith("/large"):
            return _send(http, 302, b"", {"Location": f"{self.large_files_at}/large{path}"})
        self._file(http, file, content, commit)

    def _describe(self, http: BaseHTTPRequestHandler, rest: str, token: str | None) -> None:
        name, tree, revision = rest.partition("/tree/")
        if not tree:
            name, _, revision = rest.partition("/revision/")
        repository = self.repositories.get(name)
        if repository is None or (repository.private and token != self.TOKEN):
            return _send(http, 401, b"", {"X-Error-Code": "RepoNotFound"})
        commit = repository.main if revision in ("", "main") else revision
        files = repository.versions.get(commit)
        if files is None:
            return _send(http, 404, b"", {"X-Error-Code": "RevisionNotFound"})
        listed = [self._entry(name, content) for name, content in sorted(files.items())]
        if tree:
            # Another list of the same files, which the programs of Hugging Face ask for.
            as_tree = [
                {
                    "type": "file",
                    "path": it["rfilename"],
                    "size": it.get("size", 0),
                    "oid": it.get("blobId", "0" * 40),
                    **({"lfs": {**it["lfs"], "oid": it["lfs"]["sha256"]}} if "lfs" in it else {}),
                }
                for it in listed
            ]
            return _send(http, 200, as_json(as_tree), {"Content-Type": "application/json"})
        found = {"id": name, "author": name.split("/")[0], "sha": commit, "siblings": listed}
        _send(http, 200, as_json(found), {"Content-Type": "application/json"})

    def _entry(self, name: str, content: bytes) -> dict[str, Any]:
        if not self.with_digests:
            return {"rfilename": name}
        if name.endswith(".safetensors"):
            sha256 = hashlib.sha256(content).hexdigest()
            large = {"sha256": sha256, "size": len(content), "pointerSize": 130}
            return {"rfilename": name, "size": len(content), "blobId": "0" * 40, "lfs": large}
        blob = hashlib.sha1(f"blob {len(content)}\0".encode() + content, usedforsecurity=False)
        return {"rfilename": name, "size": len(content), "blobId": blob.hexdigest()}

    def _file(self, http: BaseHTTPRequestHandler, name: str, content: bytes, commit: str) -> None:
        self.gate.wait(20)
        content = self.instead.get(name, content)
        start = 0
        wanted = http.headers.get("range")
        if wanted and not self.whole_only:
            start = int(wanted.removeprefix("bytes=").rstrip("-"))
        rest = content[start:]
        http.send_response(206 if start else 200)
        http.send_header("Content-Length", str(len(rest)))
        # The programs of Hugging Face refuse a file without these two.
        http.send_header("X-Repo-Commit", commit)
        http.send_header("ETag", f'"{hashlib.sha256(content).hexdigest()}"')
        http.end_headers()
        if http.command == "HEAD":
            return
        stops = self.break_at.get(name)
        if stops:
            http.wfile.write(rest[: max(stops.pop(0) - start, 0)])
            http.wfile.flush()
            http.connection.close()
            http.close_connection = True
            return
        http.wfile.write(rest)


def _send(
    http: BaseHTTPRequestHandler, status: int, body: bytes, headers: Mapping[str, str]
) -> None:
    http.send_response(status)
    for name, value in headers.items():
        http.send_header(name, value)
    http.send_header("Content-Length", str(len(body)))
    http.end_headers()
    if http.command != "HEAD":
        http.wfile.write(body)


class StreamingEgress(FakeEgress):
    """`FakeEgress` reads a whole answer before it hands it over. This one lets it through piece
    by piece, with the same check in front of each request."""

    def client(self, purpose: EgressPurpose, **options: Any) -> httpx.Client:
        def check(request: httpx.Request) -> None:
            self.check(str(request.url), purpose)

        return httpx.Client(trust_env=False, event_hooks={"request": [check]}, **options)


class StreamingSecurity(FakeSecurity):
    def __init__(self) -> None:
        super().__init__()
        self.egress = StreamingEgress()


def names_of(folder: Path) -> Iterator[str]:
    return (p.relative_to(folder).as_posix() for p in sorted(folder.rglob("*")) if p.is_file())

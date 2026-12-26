"""Keeps the files of a copy in a pod of the customer's cluster. Needs only Python.

    python3 -I keeper_there.py take     takes the files from the app
    python3 -I keeper_there.py show     tells the app their digests, and writes nothing
    python3 -I keeper_there.py check    compares them with the list, and ends

The model server starts only after `check` has ended well, so a file that somebody has changed is
never loaded again. The app reaches this program through the API of the cluster, and sends a key
that only this copy has.
"""

import hashlib
import json
import os
import re
import secrets
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Any

FOLDER = Path(os.environ.get("NX_FILES", "/files"))
LIST = Path(os.environ.get("NX_LIST", "/program/files.json"))
PORT = 8080
KEY_HEADER = "X-Nx-Key"
MOST_BYTES = 64 * 1024 * 1024
NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)?")
BLOCK = 1 << 20


def look(folder: Path) -> dict[str, dict[str, Any]]:
    """Every file with its size and its SHA-256, by name."""
    found = {}
    for path in sorted(folder.rglob("*")):
        # A disk of a cluster can have a folder of its own at its root.
        if not path.is_file() or path.is_symlink() or "lost+found" in path.parts:
            continue
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while block := stream.read(BLOCK):
                digest.update(block)
        name = path.relative_to(folder).as_posix()
        found[name] = {"size": path.stat().st_size, "sha256": digest.hexdigest()}
    return found


def compare(wanted: dict[str, str], found: dict[str, dict[str, Any]]) -> list[str]:
    said = [f"{name} is missing" for name in sorted(wanted.keys() - found.keys())]
    said += [f"{name} was added" for name in sorted(found.keys() - wanted.keys())]
    both = sorted(wanted.keys() & found.keys())
    return said + [f"{name} was changed" for name in both if found[name]["sha256"] != wanted[name]]


class Looking:
    """Reads all files in a thread of its own, because that takes minutes for a large model."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {"state": "none"}

    def begin(self) -> None:
        with self.lock:
            if self.state["state"] == "working":
                return
            self.state = {"state": "working"}
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self) -> None:
        try:
            self.state = {"state": "done", "files": look(self.folder)}
        except OSError as error:
            self.state = {"state": "failed", "reason": type(error).__name__}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], folder: Path, key: str, *, takes: bool) -> None:
        super().__init__(address, Handler)
        self.folder, self.key, self.takes = folder, key, takes
        self.looking = Looking(folder)

    def server_bind(self) -> None:
        """Without the name of this pod. Nobody needs it, and where the rules of the cluster allow
        no question to its name service, Python would wait for an answer."""
        TCPServer.server_bind(self)


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, format: str, *args: Any) -> None:
        """The names of the files are no business of the cluster's log."""

    def _say(self, status: int, **said: Any) -> None:
        body = json.dumps(said).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _may(self) -> bool:
        if secrets.compare_digest(self.headers.get(KEY_HEADER, ""), self.server.key):
            return True
        # Not 401 or 403: the API of the cluster uses these for the account of the app.
        self.close_connection = True
        self._say(409, error="key")
        return False

    def do_GET(self) -> None:
        if self.path == "/ready":
            self._say(200)
        elif self._may():
            if self.path == "/digests":
                self._say(200, **self.server.looking.state)
            elif self.path == "/sizes":
                sizes = {
                    path.relative_to(self.server.folder).as_posix(): path.stat().st_size
                    for path in self.server.folder.rglob("*")
                    if path.is_file()
                }
                self._say(200, files=sizes)
            else:
                self._say(404, error="path")

    def do_POST(self) -> None:
        if not self._may():
            return
        self.rfile.read(self._length())
        if self.path != "/digests":
            self._say(404, error="path")
            return
        self.server.looking.begin()
        self._say(200)

    def do_PUT(self) -> None:
        """`/files/<offset>/<name>`: a piece of a file, with its SHA-256 beside it."""
        if not self._may():
            return
        _, kind, offset, *rest = [*self.path.split("/", 3), "", "", ""][:5]
        name, length = rest[0], self._length()
        if kind != "files" or not self.server.takes or not offset.isdigit():
            self.close_connection = True
            self._say(404, error="path")
            return
        if not NAME.fullmatch(name) or length > MOST_BYTES:
            self.close_connection = True
            self._say(400, error="name or size")
            return
        data = self.rfile.read(length)
        if hashlib.sha256(data).hexdigest() != self.headers.get("X-Sha256"):
            self._say(422, error="digest")
            return
        path = self.server.folder / name
        path.parent.mkdir(exist_ok=True)
        size = path.stat().st_size if path.is_file() else 0
        if int(offset) > size:
            self._say(422, error="gap")
            return
        try:
            with path.open("r+b" if path.is_file() else "wb") as stream:
                stream.seek(int(offset))
                stream.write(data)
                stream.truncate()
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as error:
            self._say(507, error=type(error).__name__)
            return
        self._say(200, size=int(offset) + length)

    def _length(self) -> int:
        length = self.headers.get("Content-Length", "0")
        return int(length) if length.isdigit() else 0


def main(way: str) -> int:
    if way == "check":
        said = compare(json.loads(LIST.read_text(encoding="utf-8")), look(FOLDER))
        # Kubernetes shows this beside the pod.
        text = "; ".join(said)[:4000] or "every file is as it was sent"
        Path(os.environ.get("NX_SAY", "/dev/termination-log")).write_text(text, encoding="utf-8")
        return 1 if said else 0
    # The first program of a container does not end by itself when the cluster asks for it. The app
    # sends a piece again that was not written to its end.
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    server = Server(("0.0.0.0", PORT), FOLDER, os.environ["NX_KEY"], takes=way == "take")  # noqa: S104
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))

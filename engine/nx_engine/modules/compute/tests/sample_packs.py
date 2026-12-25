"""A small made-up pack, a made-up key, and a stand-in for the servers of the parts."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import tarfile
import zipfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nx_engine.contracts.compute import GpuVendor, OperatingSystem, PackKind
from nx_engine.modules.compute.packs.manifest import (
    GpuNeeds,
    Manifest,
    Part,
    Platform,
    SignedManifest,
    open_manifest,
    sign,
)
from nx_engine.modules.compute.packs.store import PackStore

KEY_ID = "sample-key"
PRIVATE_KEY = Ed25519PrivateKey.generate()
KEYS = {KEY_ID: base64.b64encode(PRIVATE_KEY.public_key().public_bytes_raw()).decode()}
ADDRESS = "https://parts.example.com/"
SITE = "python/lib/python3.12/site-packages"


def tar(files: Mapping[str, bytes], links: Mapping[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files.items():
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(content), 0o755
            archive.addfile(entry, io.BytesIO(content))
        for name, target in (links or {}).items():
            entry = tarfile.TarInfo(name)
            entry.type, entry.linkname = tarfile.SYMTYPE, target
            archive.addfile(entry)
    return buffer.getvalue()


def zipped(files: Mapping[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


PYTHON = tar(
    {
        "python/bin/python3.12": b"#!sample python",
        "python/share/notes.txt": b"left out",
        "python/lib/python3.12/lib-dynload/_dbm.cpython-312-x86_64-linux-gnu.so": b"left out",
    },
    links={"python/bin/python": "python3.12"},
)
WHEEL = zipped(
    {
        "sample_lib/__init__.py": b"NAME = 'sample'\n",
        "sample_lib/__pycache__/__init__.cpython-312.pyc": b"compiled elsewhere",
        "sample_lib/large.bin": bytes(range(256)) * 9000,
        "sample_lib-1.0.data/purelib/extra/__init__.py": b"",
        "sample_lib-1.0.data/data/share/data.txt": b"data",
        "sample_lib-1.0.data/scripts/sample": b"#!python",
        "sample_lib-1.0.dist-info/METADATA": b"Name: sample-lib\n",
    }
)


def part(name: str, content: bytes, **values: object) -> Part:
    settings: dict[str, object] = {"format": "wheel", "licence": "MIT"} | values
    return Part.model_validate(
        {
            "name": name,
            "url": ADDRESS + name,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            **settings,
        }
    )


CONTENT = {"python.tar.gz": PYTHON, "sample_lib-1.0-py3-none-any.whl": WHEEL}


def manifest(version: str = "1.0.0", *, gpu: GpuNeeds | None = None, **changes: object) -> Manifest:
    values: dict[str, object] = {
        "kind": PackKind.TRAINER,
        "version": version,
        "name": "Sample pack",
        "platform": Platform(os=OperatingSystem.LINUX, architecture="x86_64"),
        "gpu": gpu,
        "parts": (
            part("python.tar.gz", PYTHON, format="tar", only=("python/bin", "python/lib")),
            part("sample_lib-1.0-py3-none-any.whl", WHEEL),
        ),
        "site": SITE,
        "prefix": "python",
        "programs": {"python": "python/bin/python3.12"},
        "installed_size": 3_000_000,
    }
    return Manifest.model_validate(values | changes)


NVIDIA = GpuNeeds(vendor=GpuVendor.NVIDIA, minimum_driver="580")


def signed(chosen: Manifest | None = None) -> SignedManifest:
    raw = (chosen or manifest()).to_bytes()
    return open_manifest(raw, sign(raw, KEY_ID, PRIVATE_KEY), KEYS)


class Server(httpx.BaseTransport):
    """Answers like a file server, also with a part of a file. `break_after` ends the
    first answers after so many bytes, as a bad line does."""

    def __init__(self, content: Mapping[str, bytes] | None = None) -> None:
        self.content = dict(CONTENT if content is None else content)
        self.break_after: list[int] = []
        self.knows_ranges = True
        self.status: list[int] = []
        self.requests: list[tuple[str, str | None]] = []
        self.sent = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.lstrip("/")
        wanted = request.headers.get("Range")
        self.requests.append((name, wanted))
        if self.status:
            return httpx.Response(self.status.pop(0))
        content = self.content.get(name)
        if content is None:
            return httpx.Response(404)
        start = 0
        if wanted and self.knows_ranges:
            match = re.fullmatch(r"bytes=(\d+)-", wanted)
            assert match
            start = int(match.group(1))
        limit = self.break_after.pop(0) if self.break_after else None

        def stream() -> Iterator[bytes]:
            for place in range(start, len(content), 65536):
                if limit is not None and place - start >= limit:
                    raise httpx.ReadError("sample: the line broke")
                piece = content[place : place + 65536]
                self.sent += len(piece)
                yield piece

        return httpx.Response(206 if start else 200, content=stream())


def store(folder: Path, server: Server | None = None, **values: object) -> PackStore:
    transport = server or Server()

    @contextmanager
    def client() -> Iterator[httpx.Client]:
        with httpx.Client(transport=transport) as opened:
            yield opened

    return PackStore(folder, client, KEYS, wait=lambda _: None, **values)  # type: ignore[arg-type]

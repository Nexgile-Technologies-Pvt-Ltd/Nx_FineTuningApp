"""No module opens a connection by itself (#188), and no key gets into the repository (#198)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from nx_engine.modules.security.egress.architecture import find, find_in
from nx_engine.modules.security.supply import leaks

ROOT = Path(__file__).resolve().parents[5]


def test_no_module_connects_without_the_check() -> None:
    findings = [str(finding) for finding in find(ROOT)]
    assert not findings, "\n" + "\n".join(findings)


@pytest.mark.parametrize(
    "code",
    [
        "import requests",
        "import urllib.request",
        "from urllib.request import urlopen",
        "from urllib import request",
        "import urllib\nurllib.request.urlopen('x')",
        "import http.client",
        "from http import client",
        "import httpx\nhttpx.get('https://example.com')",
        "import httpx as h\nwith h.Client() as http: ...",
        "from httpx import AsyncClient",
        "import socket\nsocket.create_connection(('example.com', 443))",
        "import socket\ns = socket.socket()\ns.connect(('example.com', 443))",
        "from socket import create_connection",
        "import asyncio\nasyncio.open_connection('example.com', 443)",
        "from asyncio import open_connection",
        "from huggingface_hub import snapshot_download",
        "def later():\n    import boto3",
        "try:\n    import paramiko\nexcept ImportError:\n    pass",
        "import paramiko  # egress:",
        "import httpx  # egress: a tool for developers\nimport requests",
    ],
)
def test_ways_out_are_found(code: str) -> None:
    assert list(find_in(code, Path("module.py")))


@pytest.mark.parametrize(
    "code",
    [
        "import httpx\ntry: ...\nexcept httpx.HTTPError: ...",
        "import httpx\ndef load(http: httpx.Client) -> httpx.Response: ...",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from httpx import Client",
        "import httpx\nfrom collections.abc import Callable\nMake = Callable[[], httpx.Client]",
        "from urllib.parse import urlsplit",
        "import socket\nserver = socket.create_server(('127.0.0.1', 0))",
        "import sqlite3\nsqlite3.connect('workspace.db')",
        "import paramiko  # egress: only inside egress.connection()",
        "import httpx  # egress: a tool for developers\nhttpx.get('https://example.com')",
    ],
)
def test_what_is_allowed(code: str) -> None:
    assert not list(find_in(code, Path("module.py")))


def test_the_message_says_what_to_do() -> None:
    (finding,) = find_in("import requests", Path("engine/x.py"))
    assert str(finding).startswith("engine/x.py:1: “requests” can connect without the check.")
    assert "security.egress.client" in str(finding)


# Passwords and keys in the repository (docs/decisions/E20.14.md)


def test_no_password_or_key_is_in_the_repository() -> None:
    assert leaks.in_repository(ROOT) == []


@pytest.mark.parametrize(
    ("text", "what"),
    [
        ("-----BEGIN " + "OPENSSH PRIVATE KEY-----\n" + "b3Blb" * 10, "a private key"),
        ('"-----BEGIN ' + "PRIVATE KEY-----\\n" + "MIIE" * 12, "a private key"),
        ("id = AKIA" + "Z" * 16, "a key of AWS"),
        ("ghp_" + "a1" * 18, "a token of GitHub"),
        ("hf_" + "a1" * 17, "a token of Hugging Face"),
        ("sk-ant-api03-" + "a1" * 20, "a key of a model provider"),
        ("AccountKey=" + "a1" * 43 + "==", "a key of Azure Storage"),
        ("https://x.blob.core.windows.net/a?sv=1&sig=" + "a1" * 22, "a signed address of Azure"),
        ("eyJ" + "a1" * 10 + ".eyJ" + "b2" * 10 + "." + "c3" * 12, "a sign-in token"),
    ],
)
def test_the_usual_keys_are_found(text: str, what: str) -> None:
    assert list(leaks.find(f"first line\n{text}\n")) == [(2, what)]


def test_a_made_up_key_can_say_so() -> None:
    assert list(leaks.find("hf_" + "a1" * 17 + "  # not a secret")) == []


def test_the_message_never_shows_the_key(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    key = "hf_" + "a1" * 17
    (tmp_path / "settings.txt").write_text(f"token: {key}\n", "utf-8")
    (tmp_path / "picture.png").write_bytes(bytes(range(256)))
    (message,) = leaks.in_repository(tmp_path)
    assert message.startswith("settings.txt:1 looks like a token of Hugging Face.")
    assert key[:10] not in message

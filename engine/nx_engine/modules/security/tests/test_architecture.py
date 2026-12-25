"""No module opens a connection by itself (#188)."""

from __future__ import annotations

from pathlib import Path

import pytest

from nx_engine.modules.security.egress.architecture import find, find_in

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

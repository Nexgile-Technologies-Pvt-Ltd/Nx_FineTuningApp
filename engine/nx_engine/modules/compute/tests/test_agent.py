"""The small SSH agent, asked as `ssh` asks it: through a named pipe on Windows, else through a
socket. It needs no SSH server, so it runs on every system."""

from __future__ import annotations

import socket
import struct
import sys
import tempfile
import threading
from collections.abc import Iterator
from multiprocessing.connection import Client
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nx_engine.modules.compute.servers.agent import (
    KEYS,
    SIGN,
    SIGNATURE,
    WHICH_KEYS,
    Agent,
    PrivateKey,
)

from .test_runs import wait_for


def text(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def ask(agent: Agent, folder: Path, *pieces: bytes) -> bytes:
    """One request, sent in these pieces."""
    if sys.platform == "win32":
        with Client(agent.address, "AF_PIPE") as pipe:
            for piece in pieces:
                pipe.send_bytes(piece)
            return bytes(pipe.recv_bytes())
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as caller:
        caller.connect(str(folder / agent.address))
        for piece in pieces:
            caller.sendall(piece)
        return caller.recv(65536)


def agents() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "ssh-agent"]


@pytest.fixture
def folder() -> Iterator[Path]:
    """As `Ssh` makes it. The folders of pytest are too deep for a socket on a Mac."""
    with tempfile.TemporaryDirectory(prefix="nx-ssh-") as made:
        yield Path(made)


def test_it_shows_its_key_signs_and_ends(folder: Path) -> None:
    before = agents()
    secret = Ed25519PrivateKey.generate()
    key = PrivateKey(secret)
    agent = Agent(key, folder)
    shown = ask(agent, folder, text(bytes([WHICH_KEYS])))
    assert shown[4] == KEYS
    assert key.blobs[0] in shown

    request = text(bytes([SIGN]) + text(key.blobs[0]) + text(b"data") + struct.pack(">I", 0))
    signed = ask(agent, folder, request[:4], request[4:20], request[20:])
    assert signed[4] == SIGNATURE
    secret.public_key().verify(signed[-64:], b"data")

    agent.close()
    # Nobody may get an answer any more, and no thread may stay for each connection.
    wait_for(lambda: not set(agents()) - set(before))
    with pytest.raises(OSError):
        ask(agent, folder, text(bytes([WHICH_KEYS])))

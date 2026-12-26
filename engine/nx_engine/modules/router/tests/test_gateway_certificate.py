"""The gateway of a team server encrypts its own port, and takes a renewed certificate (NFR-11).

These tests are here and not in ``gateway/``, because only the engine can make a certificate.
"""

from __future__ import annotations

import socket
import ssl
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from nx_gateway.certificate import Certificate
from nx_gateway.listener import make_server

from nx_engine.testing import write_certificate


@pytest.fixture
def certificate(tmp_path: Path) -> Certificate:
    write_certificate(tmp_path / "tls")
    return Certificate(tmp_path / "tls")


@pytest.fixture
def port(certificate: Certificate) -> Iterator[int]:
    async def app(_scope: object, _receive: object, _send: object) -> None:
        raise AssertionError("Nobody sends a request here.")

    listener = socket.create_server(("127.0.0.1", 0))
    server = make_server(app, certificate=certificate)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
    thread.start()
    yield listener.getsockname()[1]
    server.should_exit = True
    thread.join()


def shown(port: int) -> str:
    return ssl.get_server_certificate(("127.0.0.1", port), timeout=10)


def test_nobody_is_refused_while_the_certificate_changes(
    certificate: Certificate, port: int, tmp_path: Path
) -> None:
    done = threading.Event()

    def renew() -> None:
        while not done.is_set():
            write_certificate(tmp_path / "tls")
            certificate.look_again()

    thread = threading.Thread(target=renew)
    thread.start()
    try:
        assert len({shown(port) for _ in range(300)}) > 1
    finally:
        done.set()
        thread.join()
    certificate.look_again()
    assert shown(port) == (tmp_path / "tls/tls.crt").read_text()


def test_a_certificate_without_its_key_leaves_the_old_one(
    certificate: Certificate, port: int, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    old = shown(port)
    _, other = write_certificate(tmp_path / "other")
    (tmp_path / "tls/tls.key").write_bytes(other.read_bytes())
    certificate.look_again()
    assert "the old one stays" in caplog.text
    assert shown(port) == old

"""The team server encrypts its own port (NFR-11)."""

from __future__ import annotations

import socket
import ssl
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn
from nx_engine.core import own_certificate
from nx_engine.core.own_certificate import OwnCertificate
from nx_engine.testing import write_certificate


@pytest.fixture
def certificate(tmp_path: Path) -> OwnCertificate:
    write_certificate(tmp_path / "tls")
    return OwnCertificate(tmp_path / "tls")


@pytest.fixture
def port(certificate: OwnCertificate) -> Iterator[int]:
    """A server as `nx_engine --mode server` starts it."""

    async def app(scope: dict[str, str], receive: object, send: object) -> None:
        assert scope["type"] == "http" and scope["scheme"] == "https"
        await send({"type": "http.response.start", "status": 200, "headers": []})  # type: ignore[operator]
        await send({"type": "http.response.body", "body": b"hello"})  # type: ignore[operator]

    listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(
            app, ssl_context_factory=lambda *_: certificate.context, log_config=None, lifespan="off"
        )
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
    thread.start()
    yield listener.getsockname()[1]
    server.should_exit = True
    thread.join()


def shown(port: int) -> str:
    return ssl.get_server_certificate(("127.0.0.1", port), timeout=10)


def test_a_renewed_certificate_is_used_without_a_restart(
    certificate: OwnCertificate,
    port: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    public = tmp_path / "tls" / "tls.crt"
    old = public.read_text()
    trusting = ssl.create_default_context(cafile=str(public))
    with httpx.Client(verify=trusting, base_url=f"https://127.0.0.1:{port}") as client:
        assert client.get("/").text == "hello"

        write_certificate(tmp_path / "tls")
        assert shown(port) == old
        monkeypatch.setattr(own_certificate, "LOOK_EVERY", 0.05)
        certificate.keep_looking()
        end = time.monotonic() + 10
        while shown(port) == old:
            assert time.monotonic() < end, "the new certificate was not used"
        certificate.stop()

        assert shown(port) == public.read_text() != old
        assert client.get("/").text == "hello"  # The open connection goes on.


def test_nobody_is_refused_while_the_certificate_changes(
    certificate: OwnCertificate, port: int, tmp_path: Path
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


def test_without_encryption_nobody_gets_an_answer(port: int) -> None:
    with pytest.raises(httpx.TransportError):
        httpx.get(f"http://127.0.0.1:{port}/", trust_env=False)


@pytest.mark.parametrize("damage", ["another key", "half a file", "no file"])
def test_a_new_certificate_that_cannot_be_used_leaves_the_old_one(
    certificate: OwnCertificate,
    port: int,
    tmp_path: Path,
    damage: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    public, private = (tmp_path / "tls" / name for name in ("tls.crt", "tls.key"))
    old = public.read_text()
    if damage == "another key":
        _, other = write_certificate(tmp_path / "other")
        private.write_bytes(other.read_bytes())
    elif damage == "half a file":
        public.write_text(old[: len(old) // 2])
    else:
        public.unlink()

    assert not certificate.look_again()
    assert "the old one stays" in caplog.text
    assert shown(port) == old

    write_certificate(tmp_path / "tls")
    assert certificate.look_again()
    assert shown(port) == public.read_text()

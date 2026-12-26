"""A small internet for tests: one HTTPS server on this computer that plays every host.

The names lead to public addresses from a table. The last step, opening the socket, is
sent to the local server instead. Everything before it is the real code: the check, the
pinned address, the certificate and the redirects.
"""

from __future__ import annotations

import socketserver
import ssl
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

PUBLIC = "93.184.216.34"
NAMES = [
    "*.example.com", "evil.example", "*.evil.example",
    # The clouds, played here. No test connects to the real ones.
    "claims.vault.azure.net", "login.microsoftonline.com",
    "secretsmanager.eu-central-1.amazonaws.com", "sts.eu-central-1.amazonaws.com",
    "secretmanager.googleapis.com", "oauth2.googleapis.com",
    "kms.eu-central-1.amazonaws.com", "cloudkms.googleapis.com",
]  # fmt: skip


class LocalServer(ThreadingHTTPServer):
    """Without a look for the name of this computer, which takes 35 seconds on the Macs of GitHub (#24)."""

    daemon_threads = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", int(self.server_address[1])


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"path": request.url.path})


class Internet:
    def __init__(self, folder: Path) -> None:
        self.respond: Callable[[httpx.Request], httpx.Response] = _ok
        self.names: dict[str, Sequence[str]] = {}
        self.unknown: set[str] = set()
        self.looked_up: list[str] = []
        self.connected: list[tuple[str, int]] = []
        self.requests: list[tuple[str, str]] = []
        """The first line and the Host header of each request that arrived."""
        self.certificate_file = folder / "company.pem"
        self._server = self._start(folder)
        self.port: int = self._server.server_port

    def look_up(self, host: str, port: int) -> Sequence[str]:
        self.looked_up.append(host)
        if host in self.unknown:
            raise OSError("no such name")
        if host.replace(".", "").isdigit() or ":" in host:
            return [host]
        return self.names.get(host, [PUBLIC])

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _start(self, folder: Path) -> ThreadingHTTPServer:
        internet = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _answer(self) -> None:
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                internet.requests.append((self.requestline, self.headers["host"]))
                url = f"https://{self.headers['host']}{self.path}"
                answer = internet.respond(
                    httpx.Request(self.command, url, headers=dict(self.headers), content=body)
                )
                self.send_response(answer.status_code)
                for name, value in answer.headers.items():
                    if name.lower() != "content-length":
                        self.send_header(name, value)
                self.send_header("content-length", str(len(answer.content)))
                self.end_headers()
                self.wfile.write(answer.content)

            do_GET = do_POST = _answer

            def do_CONNECT(self) -> None:
                """Plays the company's proxy, and then the host behind it."""
                internet.requests.append((self.requestline, self.headers["host"]))
                self.send_response(200)
                self.end_headers()
                inner = context.wrap_socket(self.connection, server_side=True)
                self.connection = inner
                self.rfile = inner.makefile("rb")
                self.wfile = socketserver._SocketWriter(inner)  # type: ignore[attr-defined]
                self.close_connection = False

            def log_message(self, *_: object) -> None:
                pass

        class Server(LocalServer):
            def handle_error(self, *_: object) -> None:
                pass

            def get_request(self) -> tuple[Any, Any]:
                connection, address = super().get_request()
                first = connection.recv(1, 2)  # MSG_PEEK: TLS starts with the byte 22
                if first == b"\x16":
                    connection = context.wrap_socket(
                        connection, server_side=True, do_handshake_on_connect=False
                    )
                return connection, address

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(_certificates(folder, self.certificate_file))
        server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def play(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Send the last step of each outgoing connection to the local server."""
        internet = self

        class Backend(httpcore.SyncBackend):
            def connect_tcp(self, host: str, port: int, *rest: Any, **more: Any) -> Any:
                internet.connected.append((host, port))
                return super().connect_tcp("127.0.0.1", internet.port, *rest, **more)

        class AsyncBackend(httpcore.AnyIOBackend):
            async def connect_tcp(self, host: str, port: int, *rest: Any, **more: Any) -> Any:
                internet.connected.append((host, port))
                return await super().connect_tcp("127.0.0.1", internet.port, *rest, **more)

        monkeypatch.setattr(httpcore, "SyncBackend", Backend)
        monkeypatch.setattr(httpcore, "AnyIOBackend", AsyncBackend)


def _certificates(folder: Path, authority_file: Path) -> Path:
    """A company with its own certificate authority. It is made new for each test run."""
    now = datetime.now(UTC)

    def certificate(
        name: str, key: Any, issuer: str, issuer_key: Any, extensions: Sequence[Any]
    ) -> x509.Certificate:
        def named(text: str) -> x509.Name:
            return x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, text)])

        made = (
            x509.CertificateBuilder()
            .subject_name(named(name))
            .issuer_name(named(issuer))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(name == issuer, None), critical=True)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
                critical=False,
            )
        )
        for extension in extensions:
            made = made.add_extension(extension, critical=False)
        return made.sign(issuer_key, hashes.SHA256())

    root_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    company = "Sample company (made up)"
    root = certificate(
        company,
        root_key,
        company,
        root_key,
        [x509.SubjectKeyIdentifier.from_public_key(root_key.public_key())],
    )
    names = x509.SubjectAlternativeName([x509.DNSName(name) for name in NAMES])
    # macOS refuses a server without this: https://support.apple.com/en-us/103769
    for_servers = x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH])
    leaf = certificate("example.com", key, company, root_key, [names, for_servers])
    pem = serialization.Encoding.PEM
    authority_file.write_bytes(root.public_bytes(pem))
    server_file = folder / "server.pem"
    server_file.write_bytes(
        leaf.public_bytes(pem)
        + key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return server_file

"""A mail server for tests: it runs on this computer only, and keeps what it gets."""

from __future__ import annotations

import base64
import socketserver
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import timedelta
from ipaddress import ip_address
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from nx_engine.core.types import utc_now


class MailServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, certificate: Path, *, from_the_start: bool) -> None:
        super().__init__(("127.0.0.1", 0), _Talk)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate)
        self.from_the_start = from_the_start
        self.offers_tls = True
        self.password = "right"
        self.unknown: set[str] = set()
        self.is_busy = False
        self.breaks_after_text = False
        self.letters: list[tuple[str, str, bytes]] = []
        """From, to and the letter."""
        self.said_without_tls: list[str] = []
        self.names: list[str] = []
        """What the app calls this computer."""

    @property
    def port(self) -> int:
        return int(self.server_address[1])


class _Talk(socketserver.StreamRequestHandler):
    server: MailServer
    timeout = 5

    def handle(self) -> None:
        self.safe = False
        if self.server.from_the_start:
            self._encrypt()
        with suppress(OSError):  # The other side can be gone, as a test wants it.
            self._talk()

    def _encrypt(self) -> None:
        self.connection = self.server.context.wrap_socket(self.connection, server_side=True)
        self.rfile = self.connection.makefile("rb")
        self.wfile = self.connection.makefile("wb", 0)
        self.safe = True

    def _say(self, text: str) -> None:
        self.wfile.write(f"{text}\r\n".encode())

    def _talk(self) -> None:
        sender = receiver = ""
        self._say("421 busy" if self.server.is_busy else "220 made-up mail server")
        while line := self.rfile.readline().decode().strip():
            word = line.split(" ")[0].upper()
            if not self.safe:
                self.server.said_without_tls.append(word)
            if word == "EHLO":
                self.server.names.append(line.partition(" ")[2])
                offer = "STARTTLS" if self.server.offers_tls and not self.safe else "AUTH PLAIN"
                self._say(f"250-hello\r\n250 {offer}")
            elif word == "STARTTLS":
                self._say("220 go on")
                self._encrypt()
            elif word == "AUTH":
                given = base64.b64decode(line.split(" ")[2]).split(b"\0")[-1].decode()
                self._say("235 fine" if given == self.server.password else "535 wrong")
            elif word == "MAIL":
                sender = line.partition("<")[2].partition(">")[0]
                self._say("250 fine")
            elif word == "RCPT":
                receiver = line.partition("<")[2].partition(">")[0]
                self._say("550 nobody here" if receiver in self.server.unknown else "250 fine")
            elif word == "DATA":
                self._say("354 go on")
                text = b"".join(iter(self.rfile.readline, b".\r\n"))
                self.server.letters.append((sender, receiver, text))
                if self.server.breaks_after_text:
                    return
                self._say("250 taken")
            elif word == "QUIT":
                self._say("221 bye")
                return
            else:
                self._say("250 fine")


def make_certificate(folder: Path) -> Path:
    """A certificate for this computer that nobody trusts, unless a test says so."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "made-up mail server")])
    names = [x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1"))]
    now = utc_now()
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    file = folder / "mail.pem"
    file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + made.public_bytes(serialization.Encoding.PEM)
    )
    return file


@contextmanager
def running(certificate: Path, *, from_the_start: bool = False) -> Iterator[MailServer]:
    with MailServer(certificate, from_the_start=from_the_start) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()

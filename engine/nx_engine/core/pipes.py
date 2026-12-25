"""Encrypted connections between the pods of one installation (E02.5).

Both sides hold the secret `gateway-key`. Each makes the same certificate from it, shows it, and accepts no other.
So nobody has to make, spread or renew certificates, and only a pod with the key can connect. The first line of a
connection says what it is for. After that it carries bytes in both directions, and nothing here reads them.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import http.client  # egress: only to the pods of this installation, whose key both sides hold
import secrets
import socket  # egress: only to the pods of this installation
import ssl
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.x509.oid import NameOID

from . import outside

NAME = "nx-gateway"
EVERYWHERE = "0.0.0.0"  # noqa: S104 - a pod. Without the key nobody gets further than the first message
BLOCK = 64 * 1024
MIN_KEY = 32
CONNECT_SECONDS = 5.0

Answer = Callable[[str, asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]
"""Gets the first line, and the connection."""


class Key:
    """What the pods of an installation make from their common secret."""

    def __init__(self, secret: str) -> None:
        self._secret = secret.encode()
        self.token = self._make(b"nx gateway control token").hex()
        """For the control door of the gateway, which asks for one."""
        private = Ed25519PrivateKey.from_private_bytes(self._make(b"nx gateway certificate"))
        self._certificate = _certificate(private)
        password = secrets.token_bytes(32)
        self._password = password
        self._private = private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(password),
        )

    def _make(self, purpose: bytes) -> bytes:
        return HKDF(hashes.SHA256(), 32, None, purpose).derive(self._secret)

    def context(self, *, listens: bool) -> ssl.SSLContext:
        """The settings for one side of a connection. Both sides show the certificate."""
        purpose = ssl.PROTOCOL_TLS_SERVER if listens else ssl.PROTOCOL_TLS_CLIENT
        context = ssl.SSLContext(purpose)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_verify_locations(cadata=self._certificate)
        with tempfile.TemporaryDirectory() as folder:
            # `ssl` reads the key only from a file. There it is sealed with a password that exists only here.
            file = Path(folder, "pair.pem")
            file.touch(0o600)
            file.write_bytes(self._private + self._certificate.encode())
            context.load_cert_chain(file, password=self._password)
        return context


def _certificate(key: Ed25519PrivateKey) -> str:
    """The same key gives the same certificate, on every day and in every pod."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAME)])
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC))
        .not_valid_after(datetime.datetime(2120, 1, 1, tzinfo=datetime.UTC))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(NAME)]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, None)
    )
    return made.public_bytes(serialization.Encoding.PEM).decode()


class Connection(http.client.HTTPConnection):
    """Speaks HTTP with a program in another pod."""

    def __init__(
        self, address: str, port: int, context: ssl.SSLContext, wants: str, *, within: float
    ) -> None:
        super().__init__(address, port, timeout=within)
        self._context, self._wants = context, wants

    def connect(self) -> None:
        """Connect, and say what the connection is for."""
        with outside.connecting(self.host):
            plain = socket.create_connection((self.host, self.port), CONNECT_SECONDS)
        self.sock = self._context.wrap_socket(plain, server_hostname=NAME)
        self.sock.sendall(f"{self._wants}\n".encode())
        self.sock.settimeout(self.timeout)


async def listen(
    address: str, port: int, context: ssl.SSLContext, answer: Answer
) -> asyncio.Server:
    """Take connections of the other pods."""

    async def take(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                line = await reader.readline()
            if line.endswith(b"\n"):
                await answer(line.decode("ascii", "replace").strip(), reader, writer)
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError):
            pass  # The other side is gone. Whoever used it sees that by itself.
        finally:
            await close(writer)

    return await asyncio.start_server(
        take, address, port, ssl=context, limit=BLOCK, ssl_handshake_timeout=CONNECT_SECONDS
    )


async def connect(
    address: str, port: int, context: ssl.SSLContext, wants: str
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Connect to another pod, and say what the connection is for."""
    async with asyncio.timeout(CONNECT_SECONDS):
        reader, writer = await asyncio.open_connection(  # egress: a pod of this installation
            address, port, ssl=context, server_hostname=NAME, limit=BLOCK
        )
    writer.write(f"{wants}\n".encode())
    return reader, writer


async def join(
    one: tuple[asyncio.StreamReader, asyncio.StreamWriter],
    other: tuple[asyncio.StreamReader, asyncio.StreamWriter],
) -> None:
    """Pass everything on in both directions, until one side hangs up. Then hang up on the other side too.

    A caller that hangs up has to stop the work of the model, so nothing waits for the other direction.
    """
    ways = [
        asyncio.create_task(_copy(one[0], other[1])),
        asyncio.create_task(_copy(other[0], one[1])),
    ]
    try:
        await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for way in ways:
            way.cancel()
        await asyncio.gather(*ways, return_exceptions=True)
        await close(one[1])
        await close(other[1])


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError):
        while block := await reader.read(BLOCK):
            writer.write(block)
            await writer.drain()


async def close(writer: asyncio.StreamWriter) -> None:
    """Hang up."""
    writer.close()
    with contextlib.suppress(OSError, TimeoutError):
        async with asyncio.timeout(1):
            await writer.wait_closed()


def key_from(folder: Path) -> Key | None:
    """The key of this installation, from the folder with its secrets."""
    try:
        text = (folder / "gateway-key").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return Key(text) if len(text) >= MIN_KEY else None

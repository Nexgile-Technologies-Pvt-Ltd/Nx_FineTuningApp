"""A small SSH agent for one key.

`ssh` cannot ask for the password of a key when it runs in the background. So the app
unlocks the key itself, keeps it in memory, and signs for `ssh` when it asks. The unlocked key is
never written to a file. It works with every version of OpenSSH, also with the one that
Windows brings, which connects to the agent through a named pipe
(https://github.com/PowerShell/openssh-portable, `fileio_connect`).

The protocol is https://datatracker.ietf.org/doc/html/draft-ietf-sshm-ssh-agent. Two
requests are answered, "which keys" and "sign". Everything else gets "failure".
"""

from __future__ import annotations

import base64
import contextlib
import socket
import struct
import sys
import threading
from collections.abc import Callable
from multiprocessing.connection import Client, Listener
from pathlib import Path
from typing import Any, Protocol

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from nx_engine.contracts.compute import ComputeError
from nx_engine.core.ids import new_id

FAILURE, WHICH_KEYS, KEYS, SIGN, SIGNATURE = 5, 11, 12, 13, 14
SHA2_256, SHA2_512 = 2, 4
"""Which digest an RSA signature uses. Without one of them it would be SHA-1, which is refused."""
MOST_BYTES = 256 * 1024
_CURVES: dict[str, hashes.HashAlgorithm] = {
    "secp256r1": hashes.SHA256(),
    "secp384r1": hashes.SHA384(),
    "secp521r1": hashes.SHA512(),
}


_RSA: dict[bool, tuple[bytes, hashes.HashAlgorithm]] = {
    False: (b"rsa-sha2-256", hashes.SHA256()),
    True: (b"rsa-sha2-512", hashes.SHA512()),
}


class KeyFileError(ComputeError):
    """The private key cannot be used."""

    code = "compute.ssh_key"
    next_step = "Choose the file with the private key, for example “id_ed25519” in the folder .ssh."


class KeyPasswordError(KeyFileError):
    code = "compute.ssh_key_password"
    next_step = "Enter the password of the key in the settings of the GPU server."


class PrivateKey:
    """A key that was unlocked, with what the agent needs of it."""

    def __init__(self, key: Any, certificate: bytes | None = None) -> None:
        self._key = key
        public = key.public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        )
        blob = base64.b64decode(public.split()[1])
        self.blobs = [blob] if certificate is None else [certificate, blob]

    def sign(self, data: bytes, flags: int) -> bytes:
        """Raises ValueError for what this key does not do."""
        if isinstance(self._key, ed25519.Ed25519PrivateKey):
            return _text(b"ssh-ed25519") + _text(self._key.sign(data))
        if isinstance(self._key, rsa.RSAPrivateKey):
            if not flags & (SHA2_256 | SHA2_512):
                raise ValueError("SHA-1 is not safe")
            name, digest = _RSA[bool(flags & SHA2_512)]
            return _text(name) + _text(self._key.sign(data, padding.PKCS1v15(), digest))
        curve = self._key.curve.name
        r, s = decode_dss_signature(self._key.sign(data, ec.ECDSA(_CURVES[curve])))
        name = b"ecdsa-sha2-nistp" + curve[4:7].encode()
        return _text(name) + _text(_number(r) + _number(s))


def read_key(path: Path, password: str | None) -> PrivateKey:
    """Raises KeyFileError and KeyPasswordError."""
    try:
        data = path.expanduser().read_bytes()[:MOST_BYTES]
    except OSError as error:
        raise KeyFileError(f"The key file cannot be read ({error.strerror}).") from None
    if data.startswith(b"PuTTY-User-Key-File"):
        raise KeyFileError(
            "This is a key of PuTTY, which has a format of its own.",
            next_step="Open it in PuTTYgen, choose Conversions, then Export OpenSSH key.",
        )
    if data.startswith((b"ssh-", b"ecdsa-", b"sk-")):
        raise KeyFileError(
            "This is the public key.",
            next_step="Choose the file with the same name, but without “.pub” at the end.",
        )
    load = (
        serialization.load_ssh_private_key
        if b"OPENSSH PRIVATE KEY" in data
        else serialization.load_pem_private_key
    )
    secret = password.encode() if password else None
    try:
        key: Any = load(data, secret)
    except TypeError:
        if password:
            key = load(data, None)  # A password for a key that has none does no harm.
        else:
            raise KeyPasswordError("This key has a password.") from None
    except UnsupportedAlgorithm:
        raise KeyFileError(
            "The app does not know this kind of key.",
            next_step="Leave the key file empty, and add the key to the SSH agent of this computer.",
        ) from None
    except ValueError:
        if password:
            raise KeyPasswordError("The password of the key is wrong.") from None
        raise KeyFileError("This file holds no private key that the app can read.") from None
    known = isinstance(key, ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey) or (
        isinstance(key, ec.EllipticCurvePrivateKey) and key.curve.name in _CURVES
    )
    if not known:
        raise KeyFileError("The app knows only keys of the kinds Ed25519, ECDSA and RSA.")
    return PrivateKey(key, _certificate(path.expanduser()))


def _certificate(path: Path) -> bytes | None:
    """Some companies sign the keys of their people. The certificate is beside the key."""
    with contextlib.suppress(OSError, ValueError, IndexError):
        return base64.b64decode(Path(f"{path}-cert.pub").read_text("ascii").split()[1])
    return None


class _Caller(Protocol):
    def read(self) -> bytes: ...

    def write(self, data: bytes) -> None: ...

    def close(self) -> None: ...


class Agent:
    """Answers `ssh` until `close`. `address` goes into the settings of `ssh`."""

    def __init__(self, key: PrivateKey, folder: Path) -> None:
        self._key = key
        self._closed = False
        self._accept: Callable[[], _Caller]
        self._stop: Callable[[], None]
        if sys.platform == "win32":
            # Only this user and the system can open it for writing, says the documentation of
            # CreateNamedPipe about a pipe without a security descriptor of its own.
            self.address = rf"\\.\pipe\nx-ssh-{new_id()}"
            pipes: Any = Listener(self.address, "AF_PIPE")
            self._accept = lambda: _Pipe(pipes.accept())
            self._stop = lambda: _close_pipes(pipes, self.address)
        else:
            self.address = "agent"  # `ssh` runs in this folder.
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(folder / self.address))
            listener.listen()
            self._accept = lambda: _Socket(listener.accept()[0])
            self._stop = lambda: _shut(listener)
        threading.Thread(target=self._serve, name="ssh-agent", daemon=True).start()

    def close(self) -> None:
        self._closed = True
        self._stop()

    def _serve(self) -> None:
        while not self._closed:
            try:
                caller = self._accept()
            except OSError:
                return
            if self._closed:
                caller.close()
                return
            threading.Thread(target=self._talk, args=(caller,), daemon=True).start()

    def _talk(self, caller: _Caller) -> None:
        waiting = b""
        try:
            while piece := caller.read():
                waiting += piece
                while len(waiting) >= 4:
                    size = struct.unpack(">I", waiting[:4])[0]
                    if size > MOST_BYTES:
                        return
                    if len(waiting) < 4 + size:
                        break
                    request, waiting = waiting[4 : 4 + size], waiting[4 + size :]
                    caller.write(_text(self.answer(request)))
        except (OSError, EOFError):
            pass
        finally:
            caller.close()

    def answer(self, request: bytes) -> bytes:
        with contextlib.suppress(ValueError, struct.error, IndexError):
            if request[0] == WHICH_KEYS:
                blobs = self._key.blobs
                keys = b"".join(_text(blob) + _text(b"") for blob in blobs)
                return bytes([KEYS]) + struct.pack(">I", len(blobs)) + keys
            if request[0] == SIGN:
                blob, rest = _cut(request[1:])
                data, rest = _cut(rest)
                if blob in self._key.blobs:
                    signature = self._key.sign(data, struct.unpack(">I", rest[:4])[0])
                    return bytes([SIGNATURE]) + _text(signature)
        return bytes([FAILURE])


class _Socket:
    def __init__(self, open_socket: socket.socket) -> None:
        self._socket = open_socket

    def read(self) -> bytes:
        return self._socket.recv(65536)

    def write(self, data: bytes) -> None:
        self._socket.sendall(data)

    def close(self) -> None:
        self._socket.close()


class _Pipe:
    """Windows. One message holds what `ssh` wrote at once, which can be part of a request."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def read(self) -> bytes:
        return bytes(self._connection.recv_bytes())

    def write(self, data: bytes) -> None:
        self._connection.send_bytes(data)

    def close(self) -> None:
        self._connection.close()


def _shut(listener: socket.socket) -> None:
    # On Linux only this wakes a thread that waits in accept().
    with contextlib.suppress(OSError):
        listener.shutdown(socket.SHUT_RDWR)
    listener.close()


def _close_pipes(pipes: Any, address: str) -> None:
    pipes.close()
    # The pipe that waits for the next caller stays open, and its thread too. A last caller wakes it.
    with contextlib.suppress(OSError):
        Client(address, "AF_PIPE").close()


def _text(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _number(value: int) -> bytes:
    return _text(value.to_bytes(value.bit_length() // 8 + 1, "big"))


def _cut(data: bytes) -> tuple[bytes, bytes]:
    size = struct.unpack(">I", data[:4])[0]
    if len(data) < 4 + size:
        raise ValueError("the request is too short")
    return data[4 : 4 + size], data[4 + size :]

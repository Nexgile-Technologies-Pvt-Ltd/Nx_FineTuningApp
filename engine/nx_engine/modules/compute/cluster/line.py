"""Waits for the pods of runs. Each pod connects to this app and proves that it belongs to a run.

- The connection is encrypted with a certificate that this app has made for itself. The job
  carries it, so a pod talks to no other program.
- The token of a pod is made from the ID of its run and a key that never leaves this app. So it
  is good for this one run, also after a restart of the app.
- From then on, the app asks and the pod answers, as with a GPU server over SSH.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import hmac
import json
import logging
import os
import secrets as random
import socket
import ssl
import tempfile
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from nx_engine.contracts.compute import ComputeError, TargetUnreachableError
from nx_engine.contracts.security import (
    EgressPermit,
    SecretNotFoundError,
    Security,
)
from nx_engine.modules.compute.servers.link import Link, helper_code

log = logging.getLogger(__name__)

NAME = "nx-engine"
"""The name in the certificate. The pod asks for it, whatever address it uses."""
_SECRET = "compute/cluster/line"
_LABEL = "Connection of the training runs in the cluster"
_YEARS = 20
_GREETING_SECONDS = 15.0
_MOST_GREETING = 4096
_AT_ONCE = 64
"""Connections that have not said yet who they are."""
_MOST_AWAY = 1000
"""Pods to remember that have nothing more to do. They end within minutes."""

_USES = x509.KeyUsage(
    digital_signature=True,
    key_cert_sign=True,
    content_commitment=False,
    key_encipherment=False,
    data_encipherment=False,
    key_agreement=False,
    crl_sign=False,
    encipher_only=False,
    decipher_only=False,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Identity:
    """What the pods know this app by."""

    certificate: str
    private_key: str
    token_key: str

    def token(self, run_id: str) -> str:
        return hmac.new(self.token_key.encode(), run_id.encode(), hashlib.sha256).hexdigest()

    @classmethod
    def new(cls) -> Identity:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAME)])
        now = datetime.datetime.now(datetime.UTC)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=365 * _YEARS))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(NAME)]), critical=False)
            # Newer versions of Python check that a certificate says all of this.
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(_USES, critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False
            )
            .sign(key, hashes.SHA256())
        )
        return cls(
            certificate=certificate.public_bytes(serialization.Encoding.PEM).decode(),
            private_key=key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ).decode(),
            token_key=random.token_urlsafe(32),
        )

    @classmethod
    def saved(cls, security: Security) -> Identity:
        """The same after each start, because the pods of the last time still use it."""
        try:
            return cls(**json.loads(security.secrets.get(_SECRET).reveal()))
        except SecretNotFoundError:
            made = cls.new()
            value = {
                "certificate": made.certificate,
                "private_key": made.private_key,
                "token_key": made.token_key,
            }
            security.secrets.put(_SECRET, json.dumps(value), label=_LABEL)
            return made


class PodLine:
    """One connection of a pod that has shown the right token."""

    def __init__(self, pod: str, line: ssl.SSLSocket, requests: IO[bytes], answers: IO[bytes]):
        self.pod = pod
        self._line = line
        self.is_closed = False
        self.requests = requests
        self.answers = answers

    def why(self) -> str:
        return ""

    def end(self) -> None:
        """Tell the pod that it has nothing more to do."""
        with contextlib.suppress(OSError, ValueError):
            self.requests.write(b'{"do": "end"}\n')
            self.requests.flush()
        self.close()

    def cut(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._line.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self.is_closed = True
        for part in (self.requests, self.answers, self._line):
            with contextlib.suppress(OSError, ValueError):
                part.close()


class _Incoming:
    """`security.egress` counts what goes out of this app. The pod has called us."""

    @property
    def permit(self) -> EgressPermit:
        raise RuntimeError("This connection came from a pod.")

    def count(self, *, sent: int = 0, received: int = 0) -> None:
        pass


class LineClosedError(TargetUnreachableError):
    code = "compute.cluster_pod_unreachable"
    next_step = "Nothing. The app goes on when the pod answers again."


class Lines:
    """The door for the pods. For all threads."""

    def __init__(self, port: int, identity: Callable[[], Identity], *, host: str = "") -> None:
        """Port 0 takes any free port, for tests."""
        self._wanted = (host, port)
        self._make = identity
        self._lock = threading.Lock()
        self._here: dict[str, dict[str, PodLine]] = {}
        """Run, then pod. They wait until somebody wants to look after the run."""
        self._away: deque[str] = deque(maxlen=_MOST_AWAY)
        self._at_work: dict[str, tuple[str, PodLine]] = {}
        """Pod, then run: the lines that somebody uses now."""
        self._door: socket.socket | None = None
        self._identity: Identity | None = None
        self._greetings = threading.BoundedSemaphore(_AT_ONCE)

    # --- the door ---

    def open(self) -> None:
        """Again and again is fine. Raises ComputeError."""
        with self._lock:
            if self._door is not None:
                return
            self._identity = self._identity or self._make()
            context = _context(self._identity)
            try:
                door = socket.create_server(self._wanted, backlog=128)
            except OSError as error:
                raise ComputeError(
                    f"The app cannot wait for the pods of runs on port {self._wanted[1]} "
                    f"({error.strerror or 'unknown reason'}).",
                    next_step="Ask the administrator of this server to choose another port.",
                ) from None
            self._door = door
        threading.Thread(
            target=self._wait, args=(door, context), name="cluster-door", daemon=True
        ).start()

    @property
    def port(self) -> int:
        assert self._door
        return int(self._door.getsockname()[1])

    @property
    def certificate(self) -> str:
        self.open()
        assert self._identity
        return self._identity.certificate

    def token(self, run_id: str) -> str:
        self.open()
        assert self._identity
        return self._identity.token(run_id)

    def close(self) -> None:
        with self._lock:
            door, self._door = self._door, None
            lines = [line for pods in self._here.values() for line in pods.values()]
            self._here.clear()
        if door is not None:
            # Closing alone does not wake the thread that waits in `accept`.
            with contextlib.suppress(OSError):
                door.shutdown(socket.SHUT_RDWR)
            door.close()
        for line in lines:
            line.close()

    # --- the pods that wait ---

    def pods(self, run_id: str) -> set[str]:
        with self._lock:
            return set(self._here.get(run_id, ()))

    def link(self, run_id: str, pod: str, folder: str) -> Link:
        """Raises LineClosedError when this pod is not there now."""
        line = self._take(run_id, pod)
        if line is None:
            raise _closed("")
        with self._lock:
            self._at_work[pod] = (run_id, line)
        code = helper_code()
        order = json.dumps({"do": "serve", "bytes": len(code)}).encode()
        return Link.over(line, _Incoming(), _closed, order + b"\n" + code, folder)

    def send_away(self, run_id: str, pod: str) -> None:
        """This pod has nothing more to do, for example because a newer one works on the run.
        It hears so now, or when it connects the next time."""
        with self._lock:
            self._away.append(pod)
        line = self._take(run_id, pod)
        if line is not None:
            line.end()

    def at_work(self) -> dict[str, str]:
        """The pods that somebody asks now, each with its run."""
        with self._lock:
            for pod, (_, line) in list(self._at_work.items()):
                if line.is_closed:
                    del self._at_work[pod]
            return {pod: run_id for pod, (run_id, _) in self._at_work.items()}

    def cut(self, pod: str) -> None:
        """End this line, also while somebody waits for an answer. A server that hangs can
        leave a connection open for ever."""
        with self._lock:
            _, line = self._at_work.pop(pod, (None, None))
        if line is not None:
            line.cut()

    def _take(self, run_id: str, pod: str) -> PodLine | None:
        with self._lock:
            pods = self._here.get(run_id, {})
            line = pods.pop(pod, None)
            if not pods:
                self._here.pop(run_id, None)
            return line

    # --- who comes in ---

    def _wait(self, door: socket.socket, context: ssl.SSLContext) -> None:
        while True:
            try:
                line, _ = door.accept()
            except OSError:
                return  # The door was closed.
            if not self._greetings.acquire(blocking=False):
                line.close()
                continue
            threading.Thread(target=self._greet, args=(line, context), daemon=True).start()

    def _greet(self, line: socket.socket, context: ssl.SSLContext) -> None:
        try:
            line.settimeout(_GREETING_SECONDS)
            _notice_a_dead_peer(line)
            safe = context.wrap_socket(line, server_side=True)
        except (OSError, ValueError):
            line.close()
            self._greetings.release()
            return
        answers, requests = safe.makefile("rb"), safe.makefile("wb")
        found = PodLine("", safe, requests, answers)
        try:
            who = json.loads(answers.readline(_MOST_GREETING))
            run_id, pod, token = str(who["run"]), str(who["pod"]), str(who["token"])
            assert self._identity
            if not hmac.compare_digest(token.encode(), self._identity.token(run_id).encode()):
                log.warning("A connection to the port for runs had a wrong token.")
                found.close()
                return
            safe.settimeout(None)
        except (OSError, ValueError, KeyError, TypeError):
            found.close()
            return
        finally:
            self._greetings.release()
        found.pod = pod
        with self._lock:
            is_away, is_open = pod in self._away, self._door is not None
            older = None
            if is_open and not is_away:
                pods = self._here.setdefault(run_id, {})
                older = pods.pop(pod, None)
                pods[pod] = found
        if older is not None:
            older.close()
        if is_away:
            found.end()
        elif not is_open:
            found.close()


def _closed(said: str) -> LineClosedError:
    return LineClosedError("The pod of this run does not answer.")


def _context(identity: Identity) -> ssl.SSLContext:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    # Python reads a certificate only from a file.
    with tempfile.TemporaryDirectory(prefix="nx-line-") as folder:
        file = Path(folder) / "line.pem"
        handle = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with open(handle, "w", encoding="ascii") as target:
            target.write(identity.private_key + identity.certificate)
        context.load_cert_chain(file)
    return context


def _notice_a_dead_peer(line: socket.socket) -> None:
    """After about 35 seconds, when a server of the cluster is gone without a word."""
    line.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    values = (
        ("TCP_KEEPIDLE", 15),
        ("TCP_KEEPINTVL", 5),
        ("TCP_KEEPCNT", 4),
        ("TCP_USER_TIMEOUT", 35_000),
    )
    for name, value in values:
        if hasattr(socket, name):  # Not all systems have all of them.
            line.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)

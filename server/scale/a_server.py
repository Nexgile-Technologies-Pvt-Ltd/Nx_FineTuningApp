"""Starts a team server as a program of its own, with a new database, for a measurement."""

from __future__ import annotations

import base64
import contextlib
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
import sqlalchemy as sa
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import new_postgres

START_SECONDS = 180


@dataclass(frozen=True, slots=True)
class Storage:
    """An S3 server with a bucket that may be filled."""

    address: str
    bucket: str
    key: str
    secret: str


@dataclass(frozen=True, slots=True)
class Running:
    """A server that answers."""

    address: str
    token: str
    database: str
    log: Path
    process: int

    def client(self) -> httpx.Client:
        """Ask it as the desktop app does."""
        return httpx.Client(  # egress: a tool of the developers
            base_url=f"{self.address}/api/v1",
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=3600,
            trust_env=False,
        )


@contextmanager
def running(storage: Storage, modules: Sequence[str]) -> Iterator[Running]:
    """A new, empty server. `NX_TEST_POSTGRES_URL` names a PostgreSQL where databases can be made."""
    with (
        new_postgres() as address,
        tempfile.TemporaryDirectory(prefix="nx-scale-") as folder,
        _started(address, storage, modules, Path(folder)) as server,
    ):
        yield server


@contextmanager
def _started(
    database: str, storage: Storage, modules: Sequence[str], folder: Path
) -> Iterator[Running]:
    """A server on this empty database."""
    url = sa.make_url(with_a_user_of_its_own(database))
    token = secrets.token_urlsafe(32)
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    hidden = folder / "secrets"
    hidden.mkdir(mode=0o700, exist_ok=True)
    for name, content in (
        ("token", token),
        ("encryption-key", base64.b64encode(secrets.token_bytes(32)).decode()),
        ("database-password", str(url.password)),
        ("storage-access-key", storage.key),
        ("storage-secret-key", storage.secret),
    ):
        (hidden / name).write_text(content)
    env = {
        **os.environ,
        "NX_SECRETS_DIR": str(hidden),
        "NX_INSTALLATION": f"scale/{url.database}",
        "NX_DATABASE_HOST": url.host or "localhost",
        "NX_DATABASE_PORT": str(url.port or 5432),
        "NX_DATABASE_NAME": url.database or "",
        "NX_DATABASE_USER": url.username or "",
        "NX_DATABASE_TLS": "off",
        "NX_STORAGE_BUCKET": storage.bucket,
        "NX_STORAGE_ENDPOINT": storage.address,
        "NX_DATA_DIR": str(folder / "data"),
        "NX_PORT": str(port),
        "NX_ENABLE_MODULES": ",".join(modules),
    }
    command = [sys.executable, "-m", "nx_engine", "--mode", "server"]
    log = folder / "server.log"
    with log.open("ab") as output:
        subprocess.run([*command, "--migrate"], env=env, stderr=output, check=True)
        process = subprocess.Popen(command, env=env, stderr=output, stdout=output)
    server = Running(f"http://127.0.0.1:{port}", token, database, log, process.pid)
    try:
        _wait(server, process)
        yield server
    finally:
        process.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(60)
        if process.poll() is None:
            process.kill()


def _wait(server: Running, process: subprocess.Popen[bytes]) -> None:
    end = time.monotonic() + START_SECONDS
    while time.monotonic() < end:
        if process.poll() is not None:
            break
        with contextlib.suppress(httpx.TransportError):
            answer = httpx.get(  # egress: a tool of the developers
                f"{server.address}/health/ready", trust_env=False
            )
            if answer.status_code == 200:
                return
        time.sleep(0.2)
    raise SystemExit(f"the server did not start:\n{server.log.read_text()[-3000:]}")

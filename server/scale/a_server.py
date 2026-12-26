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

    def most_memory(self) -> int:
        """The largest use of memory since the start, in bytes. Linux only."""
        status = Path(f"/proc/{self.process}/status").read_text(encoding="ascii")
        [line] = [it for it in status.splitlines() if it.startswith("VmHWM:")]
        return int(line.split()[1]) * 1024

    def client(self) -> httpx.Client:
        """Ask it as the desktop app does."""
        return httpx.Client(  # egress: a tool of the developers
            base_url=f"{self.address}/api/v1",
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=3600,
            trust_env=False,
        )


@contextmanager
def running(
    storage: Storage, modules: Sequence[str], *, keep: Path | None = None
) -> Iterator[Running]:
    """A new, empty server. `NX_TEST_POSTGRES_URL` names a PostgreSQL where databases can be made.

    With the folder `keep` its data stays, and the next call with this folder finds it again."""
    if keep is not None:
        with _started(kept_database(keep), storage, modules, keep) as server:
            yield server
        return
    with (
        new_postgres() as address,
        tempfile.TemporaryDirectory(prefix="nx-scale-") as folder,
        _started(address, storage, modules, Path(folder)) as server,
    ):
        yield server


def kept_database(folder: Path) -> str:
    """The database of an earlier call, or a new one."""
    url = sa.make_url(os.environ["NX_TEST_POSTGRES_URL"])
    name = folder / "database"
    if not name.exists():
        folder.mkdir(parents=True, exist_ok=True)
        made = f"nx_scale_{secrets.token_hex(6)}"
        engine = sa.create_engine(url, isolation_level="AUTOCOMMIT", poolclass=sa.NullPool)
        with engine.connect() as connection:  # egress: the database of the test computer
            connection.exec_driver_sql(f'CREATE DATABASE "{made}"')
        name.write_text(made, encoding="utf-8")
    kept = url.set(database=name.read_text(encoding="utf-8"))
    return kept.render_as_string(hide_password=False)


def environment(
    database: str, storage: Storage, modules: Sequence[str], folder: Path, *, backups: str = ""
) -> dict[str, str]:
    """What a server on this database needs to know. Its secrets go into `folder`. `backups` names a bucket."""
    url = sa.make_url(with_a_user_of_its_own(database))
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    hidden = folder / "secrets"
    hidden.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (hidden / "encryption-key").exists():
        key = base64.b64encode(secrets.token_bytes(32)).decode()
        (hidden / "encryption-key").write_text(key)
    for name, content in (
        ("token", secrets.token_urlsafe(32)),
        ("database-password", str(url.password)),
        ("storage-access-key", storage.key),
        ("storage-secret-key", storage.secret),
        ("backup-access-key", storage.key),
        ("backup-secret-key", storage.secret),
        ("backup-key", "made-up " * 5),
    ):
        (hidden / name).write_text(content)
    return {
        "NX_SECRETS_DIR": str(hidden),
        "NX_INSTALLATION": f"scale/{url.database}",
        "NX_DATABASE_HOST": url.host or "localhost",
        "NX_DATABASE_PORT": str(url.port or 5432),
        "NX_DATABASE_NAME": url.database or "",
        "NX_DATABASE_USER": url.username or "",
        "NX_DATABASE_TLS": "off",
        "NX_STORAGE_BUCKET": storage.bucket,
        "NX_STORAGE_ENDPOINT": storage.address,
        "NX_BACKUP_BUCKET": backups,
        "NX_BACKUP_ENDPOINT": storage.address,
        "NX_DATA_DIR": str(folder / "data"),
        "NX_PORT": str(port),
        "NX_ENABLE_MODULES": ",".join(modules),
    }


@contextmanager
def _started(
    database: str, storage: Storage, modules: Sequence[str], folder: Path
) -> Iterator[Running]:
    """A server on this empty database."""
    its = environment(database, storage, modules, folder)
    env = {**os.environ, **its}
    command = [sys.executable, "-m", "nx_engine", "--mode", "server"]
    log = folder / "server.log"
    with log.open("ab") as output:
        subprocess.run([*command, "--migrate"], env=env, stderr=output, check=True)
        process = subprocess.Popen(command, env=env, stderr=output, stdout=output)
    address = f"http://127.0.0.1:{its['NX_PORT']}"
    token = (folder / "secrets" / "token").read_text()
    server = Running(address, token, database, log, process.pid)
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

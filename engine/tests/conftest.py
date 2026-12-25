"""What the tests of the team server share."""

from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from nx_engine.core.settings import Bucket, DatabaseServer, ServerSettings, Settings
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import PLAYED

SERVER_TOKEN = "a made-up token with more than 32 characters"


class Door:
    """Stands between the engine and its database or storage, and can be shut, as when a network fails."""

    def __init__(self, host_name: str, port: int) -> None:
        self._target = (host_name, port)
        self._links: list[socket.socket] = []
        self.is_open = True
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                near, _ = self._listener.accept()
                if not self.is_open:
                    near.close()
                    continue
                far = socket.create_connection(self._target)
                self._links += [near, far]
                for link in (near, far):
                    link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                for source, goal in ((near, far), (far, near)):
                    threading.Thread(target=self._pass_on, args=(source, goal), daemon=True).start()

    def _pass_on(self, source: socket.socket, goal: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                goal.sendall(data)
        for link in (source, goal):
            with contextlib.suppress(OSError):
                link.shutdown(socket.SHUT_RDWR)

    def shut(self) -> None:
        self.is_open = False
        while self._links:
            link = self._links.pop()
            with contextlib.suppress(OSError):
                link.shutdown(socket.SHUT_RDWR)
            link.close()

    def close(self) -> None:
        self.shut()
        self._listener.close()


@pytest.fixture(scope="session")
def storage_port() -> Iterator[int]:
    """An S3-compatible server on this computer. It keeps everything in memory."""
    from botocore.session import get_session
    from moto.server import ThreadedMotoServer

    storage = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    storage.start()
    _, port = storage.get_host_and_port()
    client = get_session().create_client(
        "s3",
        region_name="us-east-1",
        endpoint_url=f"http://127.0.0.1:{port}",
        aws_access_key_id="made-up",
        aws_secret_access_key="made-up",
    )
    for name in ("files", "backups"):
        client.create_bucket(Bucket=name)
    yield port
    storage.stop()


@pytest.fixture
def doors(empty_postgres: str, storage_port: int) -> Iterator[dict[str, Door]]:
    address = sa.make_url(empty_postgres)
    found = {
        "database": Door(address.host or "localhost", address.port or 5432),
        "storage": Door("127.0.0.1", storage_port),
    }
    yield found
    for door in found.values():
        door.close()


@pytest.fixture
def server_settings(empty_postgres: str, doors: dict[str, Door], tmp_path: Path) -> Settings:
    """The settings of a team server that nobody has installed yet."""
    address = sa.make_url(with_a_user_of_its_own(empty_postgres))
    installation = f"tests/{address.database}"
    database = DatabaseServer(
        host="127.0.0.1",
        port=doors["database"].port,
        name=address.database or "",
        user=address.username or "",
        password=str(address.password),
        encrypted=False,
    )
    bucket = Bucket(
        name="files",
        prefix=installation,
        endpoint=f"http://127.0.0.1:{doors['storage'].port}",
        access_key="made-up",
        secret_key="made-up",
    )
    return Settings(
        data_dir=tmp_path / "data",
        token=SERVER_TOKEN,
        allow_fakes=True,
        disable_modules=PLAYED,
        server=ServerSettings(installation=installation, database=database, bucket=bucket),
    )

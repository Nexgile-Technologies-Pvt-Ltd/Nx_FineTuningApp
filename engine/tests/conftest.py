"""What the tests of the team server share."""

from __future__ import annotations

import contextlib
import os
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol

import pytest
import sqlalchemy as sa
from nx_engine.core import db, server
from nx_engine.core.models import ServerRow
from nx_engine.core.modules import enabled_modules
from nx_engine.core.settings import Bucket, DatabaseServer, ServerSettings, Settings
from nx_engine.modules.security.identity import separation
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import PLAYED, new_postgres
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

SERVER_TOKEN = "a made-up token with more than 32 characters"


class WithTables(Protocol):
    """See the fixture `with_tables`."""

    def __call__(self, settings: Settings, *, separated: bool = False) -> None: ...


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
        server=ServerSettings(
            installation=installation, name="Made-up team", database=database, bucket=bucket
        ),
    )


@pytest.fixture(scope="session")
def with_tables() -> Iterator[WithTables]:
    """Gives the empty database of a server all tables, as a copy of one that was made for this choice of modules.

    It still belongs to nobody, so the test calls `server.migrate` as an installation does. With `separated` the
    database also hides the rows of a project, as it does since the first start with sign-in.
    """
    made: dict[tuple[frozenset[str], bool], str] = {}

    def fill(settings: Settings, *, separated: bool = False) -> None:
        assert settings.server
        modules = list(enabled_modules(settings.enable_modules, settings.disable_modules))
        wanted = (frozenset(module.name for module in modules), separated)
        if wanted not in made:
            address = sa.make_url(with_a_user_of_its_own(open_ones.enter_context(new_postgres())))
            database = replace(settings.server.database, name=address.database or "")
            server.migrate(
                replace(settings, server=replace(settings.server, database=database)), modules
            )
            tables = db.Database(sa.make_url(address))
            if separated:
                separation.set_up(tables, modules)
            with tables.engine.begin() as connection:
                connection.execute(sa.delete(ServerRow))  # it belongs to no installation yet
            tables.close()
            made[wanted] = database.name
        own, name = settings.server.database, settings.server.database.name
        everything = sa.create_engine(
            os.environ["NX_TEST_POSTGRES_URL"], isolation_level="AUTOCOMMIT", poolclass=sa.NullPool
        )
        with everything.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE "{name}"')
            connection.exec_driver_sql(
                f'CREATE DATABASE "{name}" TEMPLATE "{made[wanted]}" OWNER "{own.user}"'
            )

    with contextlib.ExitStack() as open_ones:
        yield fill


class Collector:
    """A stand-in for the OpenTelemetry collector of a customer. It keeps what it gets."""

    def __init__(self) -> None:
        self.spans: list[tuple[str, Any]] = []
        self.keys: set[str | None] = set()
        self.wait = 0.0
        there = self

        class Door(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                assert self.path == "/v1/traces"
                body = self.rfile.read(int(self.headers["content-length"]))
                time.sleep(there.wait)
                there.keys.add(self.headers["x-key"])
                for found in ExportTraceServiceRequest.FromString(body).resource_spans:
                    [service] = [
                        it.value.string_value
                        for it in found.resource.attributes
                        if it.key == "service.name"
                    ]
                    for scope in found.scope_spans:
                        there.spans += [(service, span) for span in scope.spans]
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_: Any) -> None:
                """Say nothing."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Door)
        self.address = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def collector() -> Iterator[Collector]:
    made = Collector()
    yield made
    made.close()

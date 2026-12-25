"""Measures how long a backup and a restore take, with made-up data. Not a test: it needs time and room.

    NX_TEST_POSTGRES_URL=postgresql+pg8000://nx:nx@localhost/postgres \\
    AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \\
    uv run python -m server.tests.measure_restore 100 --storage https://storage.example.com

The storage needs the empty buckets `made-up-files` and `made-up-backups`, and room for three times the amount: the
files, the backup and the restored files. One part in ten of the amount goes into the database.
"""

from __future__ import annotations

import argparse
import io
import os
import random
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.core import artifacts, db, disks, server
from nx_engine.core.api import create_app
from nx_engine.core.backup import make
from nx_engine.core.backup_place import Place
from nx_engine.core.modules import ModuleInfo, enabled_modules
from nx_engine.core.restore import restore
from nx_engine.core.settings import (
    BackupSettings,
    Bucket,
    DatabaseServer,
    ServerSettings,
    Settings,
)
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import new_postgres

GIGABYTE = 1_000_000_000
SIZES = ((4_000_000_000, 0.4), (50_000_000, 0.3), (2_000_000, 0.2), (100_000, 0.1))
"""Made-up files: how large they are, and their part of all bytes. As weights, datasets and documents may be."""


class Noise(io.RawIOBase):
    """Bytes that no compression makes smaller. They are not secret, so the fast generator is enough."""

    BLOCK = random.Random(209).randbytes(64_000_000)

    def __init__(self, number: int, size: int) -> None:
        self._left, self._number = size, number

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        size = min(self._left, size if size >= 0 else self._left, 8_000_000)
        if not size:
            return b""
        start = random.Random(self._number * 1_000_003 + self._left).randrange(
            len(self.BLOCK) - size
        )
        self._left -= size
        return self.BLOCK[start : start + size]


def fill(files: int, rows: int) -> None:
    """Put made-up files and rows into the open workspace."""
    number = 0
    for size, part in SIZES:
        for _ in range(round(files * part / size)):
            number += 1
            digest = artifacts.put(Noise(number, size), "weights")  # type: ignore[arg-type]
            artifacts.use(digest, "made-up", str(number), label=f"Made-up file {number}")
    with db.current().engine.begin() as connection:
        text = "(SELECT string_agg(md5(n::text || i::text), '') FROM generate_series(1, 30) i)"
        connection.execute(
            sa.text(
                "INSERT INTO hello_greetings (id, name, message, created_at) "
                f"SELECT gen_random_uuid()::text, n::text, {text}, now() FROM generate_series(1, {rows // 1000}) n"
            )
        )


def installation(address: str, storage: str) -> Settings:
    """The settings of a server with an empty database."""
    url = sa.make_url(with_a_user_of_its_own(address))
    name = f"measure/{url.database}"
    database = DatabaseServer(
        host=url.host or "localhost",
        port=url.port or 5432,
        name=url.database or "",
        user=url.username or "",
        password=str(url.password),
        encrypted=False,
    )
    bucket = Bucket(
        name="made-up-files",
        prefix=name,
        endpoint=storage,
        access_key=os.environ.get("AWS_ACCESS_KEY_ID"),
        secret_key=os.environ.get("AWS_SECRET_ACCESS_KEY"),
    )
    backup = BackupSettings(replace(bucket, name="made-up-backups"), keys=("made-up " * 5,))
    return Settings(
        data_dir=Path(tempfile.mkdtemp(prefix="nx-measure-")),
        token="made-up " * 5,
        allow_fakes=True,
        server=ServerSettings(
            installation=name, database=database, bucket=bucket, backup=backup, secrets=()
        ),
    )


def timed[T](what: str, do: Callable[[], T]) -> T:
    """Do something, and print how long it took."""
    began = time.monotonic()
    done = do()
    print(f"{what}: {time.monotonic() - began:,.1f} s", flush=True)
    return done


def main() -> None:
    """Fill a server, make two backups, and restore the second one into another server."""
    arguments = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    arguments.add_argument("gigabytes", type=float)
    arguments.add_argument("--storage", required=True, help="the address of an S3 server")
    given = arguments.parse_args()
    size = round(given.gigabytes * GIGABYTE)
    print(f"{given.gigabytes} GB of made-up data, {os.cpu_count()} processor cores", flush=True)
    with new_postgres() as first, new_postgres() as second:
        old, fresh = installation(first, given.storage), installation(second, given.storage)
        modules = list(enabled_modules(old.enable_modules, old.disable_modules))
        try:
            _measure(old, fresh, modules, size)
        finally:
            for settings in (old, fresh):
                shutil.rmtree(settings.data_dir)


@contextmanager
def _open(settings: Settings) -> Iterator[None]:
    with TestClient(create_app(settings)):
        yield


def _measure(old: Settings, fresh: Settings, modules: list[ModuleInfo], size: int) -> None:
    there = old.server
    assert there
    server.migrate(old, modules)
    with _open(old):
        timed("Making the data", lambda: fill(round(size * 0.9), round(size * 0.1)))
        place = Place(there, old.data_dir)
        first = timed("The first backup", lambda: make(there, place))
        print(
            f"  {first.head.rows:,} rows, {first.head.files:,} files, {disks.size_text(first.head.size)}"
        )
        timed("The next backup, with nothing new", lambda: make(there, place))
    report = timed(
        "The restore",
        lambda: restore(
            fresh, modules, "latest", prefix=there.installation, failed_at=datetime.now(UTC)
        ),
    )
    assert report
    print(report.text(), flush=True)


if __name__ == "__main__":
    main()

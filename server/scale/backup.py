"""Measures a backup and a restore of a server that `server.scale --keep` has filled (NFR-9).

    uv run python -m server.scale.backup --keep <folder> --storage https://storage.example.com

The storage needs the empty bucket `made-up-backups` too, and the database server room for a second database of the
same size. With `--move`, the first one goes away before the restore, for a computer without that room.
"""

from __future__ import annotations

import argparse
import os
import resource
import shutil
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.core import backup_watch, disks, jobs, server, server_settings
from nx_engine.core.api import create_app
from nx_engine.core.backup import BACKUP
from nx_engine.core.jobs import FINAL, JobState
from nx_engine.core.modules import enabled_modules
from nx_engine.core.restore import restore
from nx_engine.core.settings import Settings
from nx_engine.testing import new_postgres

from server.tests.measure_restore import timed

from .__main__ import MODULES
from .a_server import Storage, environment, kept_database

BACKUPS = "made-up-backups"


def _settings(database: str, storage: Storage, modules: Sequence[str], folder: Path) -> Settings:
    names = environment(database, storage, modules, folder, backups=BACKUPS)
    os.environ.update(names)  # The module `security` reads the key of the server by itself.
    return server_settings.read(names)


def _remove(database: str, storage: Storage, folder: Path) -> None:
    """The made-up server is gone: its database, its files and its folder."""
    import boto3  # type: ignore[import-untyped]  # egress: a tool of the developers

    url = sa.make_url(database)
    engine = sa.create_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=sa.NullPool
    )
    with engine.connect() as connection:  # egress: the database of the test computer
        connection.exec_driver_sql(f'DROP DATABASE "{url.database}" WITH (FORCE)')
    bucket = boto3.resource(
        "s3",
        endpoint_url=storage.address,
        aws_access_key_id=storage.key,
        aws_secret_access_key=storage.secret,
        region_name="us-east-1",
    ).Bucket(storage.bucket)
    bucket.objects.filter(Prefix=f"scale/{url.database}/").delete()
    shutil.rmtree(folder)


def _back_up(what: str) -> None:
    """Make a backup as the server does it, in a process of its own."""
    job = jobs.submit(BACKUP)
    while (done := jobs.get(job)).state not in FINAL:
        time.sleep(1)
    if done.state is not JobState.SUCCEEDED or not (done.started_at and done.finished_at):
        raise SystemExit(f"{what} failed: {done.reason}")
    made = done.result or {}
    print(f"{what}: {(done.finished_at - done.started_at).total_seconds():,.1f} s", flush=True)
    size = disks.size_text(made["size"])
    print(
        f"  {made['rows']:,} rows, {made['files']:,} files, {size}, {made['new_pieces']:,} new pieces"
    )


def main() -> None:
    """Back up the filled server twice, and restore the second backup into another one."""
    arguments = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    arguments.add_argument(
        "--keep", type=Path, required=True, help="the folder of the filled server"
    )
    arguments.add_argument("--storage", required=True, help="the address of an S3 server")
    arguments.add_argument("--move", action="store_true", help="delete the filled server first")
    given = arguments.parse_args()
    if sys.platform != "linux":
        raise SystemExit("This tool runs on Linux, as the server does.")
    if not (given.keep / "database").exists():
        raise SystemExit(f"{given.keep} holds no filled server.")
    storage = Storage(
        address=given.storage,
        bucket="made-up-files",
        key=os.environ["AWS_ACCESS_KEY_ID"],
        secret=os.environ["AWS_SECRET_ACCESS_KEY"],
    )
    database = kept_database(given.keep)
    old = _settings(database, storage, MODULES, given.keep)
    modules = list(enabled_modules(old.enable_modules, old.disable_modules))
    there = old.server
    assert there
    server.migrate(old, modules)
    backup_watch._start_due = lambda now: None  # Otherwise the server would start one beside ours.
    with TestClient(create_app(old)):
        _back_up("The first backup")
        _back_up("The next backup, with nothing new")
    if given.move:
        timed("Deleting the first server", lambda: _remove(database, storage, given.keep))
    with (
        new_postgres() as address,
        tempfile.TemporaryDirectory(prefix="nx-scale-") as folder,
    ):
        fresh = _settings(address, storage, MODULES, Path(folder))
        report = timed(
            "The restore",
            lambda: restore(
                fresh, modules, "latest", prefix=there.installation, failed_at=datetime.now(UTC)
            ),
        )
        assert report
        print(report.text())
    for what, who in (("restore", resource.RUSAGE_SELF), ("backups", resource.RUSAGE_CHILDREN)):
        most = resource.getrusage(who).ru_maxrss
        print(f"The {what} needed at most {most / 1e6:.1f} GB of memory.")


if __name__ == "__main__":
    main()

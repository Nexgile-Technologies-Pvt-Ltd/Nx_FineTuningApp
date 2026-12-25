"""Runs a Python file in which every engine is a team server: `python as_server.py <file> [...]`.

`acceptance.py` puts it in the place of Python. Many acceptance scenarios start an engine of their own, because
their stand-ins have to work inside it. Each one asks `create_app` for an engine of the desktop app. Here it gets
the same engine with PostgreSQL, a bucket and the settings of a server, and nothing in the scenario changes.
"""

from __future__ import annotations

import base64
import contextlib
import os
import runpy
import secrets
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import sqlalchemy as sa
from fastapi import FastAPI
from nx_engine.core import api, server
from nx_engine.core.modules import enabled_modules
from nx_engine.core.settings import Bucket, DatabaseServer, ServerSettings, Settings
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import new_postgres

STORAGE = "NX_TEST_STORAGE"
"""The address of an S3 server with a bucket of the name `files`, for the user `made-up`."""


def server_on(database: str) -> ServerSettings:
    """A server that uses this empty database."""
    url = sa.make_url(with_a_user_of_its_own(database))
    installation = f"acceptance/{url.database}"
    return ServerSettings(
        installation=installation,
        database=DatabaseServer(
            host=url.host or "localhost",
            port=url.port or 5432,
            name=url.database or "",
            user=url.username or "",
            password=str(url.password),
            encrypted=False,
        ),
        bucket=Bucket(
            name="files",
            prefix=installation,
            endpoint=os.environ[STORAGE],
            access_key="made-up",
            secret_key="made-up",
        ),
        name="Made-up team",
    )


def main() -> None:
    """Run the file."""
    file, *arguments = sys.argv[1:]
    usual = api.create_app
    # An engine that starts a second time with the same folder finds its data again.
    servers: dict[Path, ServerSettings] = {}
    with contextlib.ExitStack() as databases, tempfile.TemporaryDirectory() as hidden:
        key = base64.b64encode(secrets.token_bytes(32)).decode()
        (Path(hidden) / "encryption-key").write_text(key, encoding="utf-8")
        os.environ["NX_SECRETS_DIR"] = hidden

        def create_app(settings: Settings) -> FastAPI:
            if settings.data_dir not in servers:
                servers[settings.data_dir] = server_on(databases.enter_context(new_postgres()))
            settings = replace(settings, server=servers[settings.data_dir])
            server.migrate(
                settings, enabled_modules(settings.enable_modules, settings.disable_modules)
            )
            return usual(settings)

        api.create_app = create_app
        sys.argv = [file, *arguments]
        sys.path[0] = str(Path(file).resolve().parent)
        runpy.run_path(file, run_name="__main__")


if __name__ == "__main__":
    main()

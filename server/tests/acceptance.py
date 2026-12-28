"""Runs the acceptance scenarios on a team server instead of the engine of the desktop app (#29).

NX_TEST_POSTGRES_URL=... uv run python -m server.tests.acceptance            all of them
NX_TEST_POSTGRES_URL=... uv run python -m server.tests.acceptance 9 11       scenarios 9 and 11

The scenarios, their stand-ins and the screens stay as they are. The database is PostgreSQL, the storage is a
bucket on this computer, and there is one access token for everybody, as in a new installation of the chart.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from nx_tasks.shell import ROOT, say

from server.scale.a_server import Storage
from server.scale.a_server import running as running_server

from .as_server import STORAGE

DESKTOP_ONLY = {
    "scenario_02": "a computer without any network cannot reach a database. `test_closed_network.py` is the one of a server",
    "scenario_08": "the project moves to another computer, into the desktop app there",
    "scenario_12": "it tests the installers and the updates of the desktop app",
}
PYTHON = """#!/bin/sh
case "$1" in
*.py) exec "{python}" "{as_server}" "$@" ;;
*) exec "{python}" "$@" ;;
esac
"""


@contextmanager
def storage() -> Iterator[Storage]:
    """An S3 server on this computer. It keeps everything in memory."""
    from botocore.session import get_session
    from moto.server import ThreadedMotoServer

    logging.getLogger("werkzeug").setLevel(logging.ERROR)  # it writes a line for each request
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    _, port = server.get_host_and_port()
    found = Storage(f"http://127.0.0.1:{port}", "files", "made-up", "made-up")
    client = get_session().create_client(
        "s3",
        region_name="us-east-1",
        endpoint_url=found.address,
        aws_access_key_id=found.key,
        aws_secret_access_key=found.secret,
    )
    client.create_bucket(Bucket=found.bucket)
    try:
        yield found
    finally:
        server.stop()


def main() -> int:
    """Run the scenarios."""
    sys.path.insert(0, str(ROOT / "tests" / "acceptance"))
    scenarios: Any = importlib.import_module("run")
    names = [scenarios.folder_of(name).name for name in sys.argv[1:]]
    chosen = names or [folder.name for folder in scenarios.with_tests()]
    for name in chosen:
        if name in DESKTOP_ONLY:
            say(f"{name} is for the desktop only: {DESKTOP_ONLY[name]}")
    chosen = [name for name in chosen if name not in DESKTOP_ONLY]
    if not chosen:
        return 0  # Without a name, `run.py` would run all of them.
    with storage() as bucket, tempfile.TemporaryDirectory(prefix="nx-python-") as folder:

        @contextmanager
        def running_engine(data_dir: Path, **_: object) -> Iterator[SimpleNamespace]:
            with running_server(bucket) as server:  # with every module
                env = {"NX_ENGINE_URL": server.address, "NX_ENGINE_TOKEN": server.token}
                yield SimpleNamespace(env=env)

        python = Path(folder) / "python"
        as_server = Path(__file__).with_name("as_server.py")
        python.write_text(PYTHON.format(python=sys.executable, as_server=as_server), "utf-8")
        python.chmod(0o700)
        with (
            patch.object(scenarios, "running_engine", running_engine),
            patch.object(sys, "executable", str(python)),
            patch.object(sys, "argv", ["run.py", *(name.split("_")[-1] for name in chosen)]),
            patch.dict(
                os.environ,
                {
                    STORAGE: bucket.address,
                    "NX_ALLOW_FAKES": "1",
                    "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}",
                },
            ),
        ):
            return int(scenarios.main())


if __name__ == "__main__":
    raise SystemExit(main())

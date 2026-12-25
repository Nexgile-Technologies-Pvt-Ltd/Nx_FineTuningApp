"""The engine of `keyboard-path.browser.ts`: `python path_engine.py`.

It is the real engine, with made-up models and a made-up training program, because the way from a
file to a tested model needs a graphics card otherwise. See `tests/api/live.py`. It prints its
address, and stops when its standard input ends.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests" / "api"))
live = importlib.import_module("live")


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="nx path é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        live.running(Path(folder)) as engine,
    ):
        sys.stdout.write(json.dumps({"url": engine.url, "token": engine.token}) + "\n")
        sys.stdout.flush()
        sys.stdin.read()


if __name__ == "__main__":
    main()

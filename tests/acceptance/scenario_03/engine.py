"""The engine of scenario 3: `python engine.py`. `own-engine.ts` starts it.

The licence gate, the client for models, the distillation, the test of teacher and student, the
prices and the activity log are the real ones. Only these are played:

- the graphics card, because the plan of a distillation asks whether the student fits on it
- the downloaded files of the student, because no training starts in this scenario

The models answer from a small server in the test, `provider.ts`. No provider is called.

It prints one line with its address, and stops when its standard input ends. A line such as
`{"days": 30}` moves the clock of the licence gate, so that an approval can end by its date.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import uvicorn
from nx_engine.contracts.catalogue import Catalogue, LocalModel, ModelEntry
from nx_engine.core import registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings

STUDENT_ID = "granite-4.2-3b"
REAL = frozenset({"datasets", "distill", "evaluation"})
"""Parts that are real here, and that may still be switched off in the app."""
PLAYED = frozenset({"compute"})


def give_files_to_the_student(folder: Path) -> None:
    files = cast(Any, registry.get(Catalogue)).files
    real = files.local

    def local(entry: ModelEntry, *, to_train: bool = False) -> LocalModel:
        if entry.id != STUDENT_ID:
            return cast(LocalModel, real(entry, to_train=to_train))
        return LocalModel(
            model_id=entry.id,
            folder=folder,
            revision=entry.revision or "",
            files={},
            weights_digest="0" * 64,
        )

    files.local = local


def move_the_clock(days: int) -> None:
    cast(Any, registry.get(Catalogue))._clock = lambda: datetime.now(UTC) + timedelta(days=days)


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener,
    ):
        settings = Settings(
            data_dir=Path(folder) / "data",
            token="sample-token",
            allow_fakes=True,
            enable_modules=REAL,
            disable_modules=PLAYED,
        )
        listener.bind(("127.0.0.1", 0))
        config = uvicorn.Config(create_app(settings), log_config=None, access_log=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, args=([listener],), daemon=True)
        thread.start()
        until = time.monotonic() + 60
        while not server.started:
            if not thread.is_alive() or time.monotonic() > until:
                raise SystemExit("The engine did not start.")
            time.sleep(0.05)
        give_files_to_the_student(Path(folder))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        print(json.dumps({"url": url, "token": settings.token}), flush=True)
        for line in sys.stdin:
            move_the_clock(json.loads(line)["days"])
            print("moved", flush=True)
        server.should_exit = True
        thread.join(30)


if __name__ == "__main__":
    main()

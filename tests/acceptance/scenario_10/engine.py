"""The engine of scenario 10: `python engine.py`. `../support/own-engine.ts` starts it.

The licence gate, the client for models, the distillation, the tests, the datasets, the training
queue, the registry, the prices and the ledger are the real ones. Only these are played:

- the graphics card and the program that trains, see `tests/api/live.py`
- the downloaded files of the student, because the made-up training does not read them
- the model server for the trained student: `models.ts` answers in its place

It prints one line with its address. Then it takes one order, `models <address>`, which says where
`models.ts` listens. It stops when its standard input ends.
"""

from __future__ import annotations

import importlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import uvicorn
from nx_engine.contracts.catalogue import Catalogue, LocalModel, ModelEntry
from nx_engine.contracts.serving import Endpoint, ModelRef, Purpose
from nx_engine.core import registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.fakes import compute, serving

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))
live = importlib.import_module("live")

STUDENT_ID = "granite-4.2-3b"
REAL = frozenset({"datasets", "distill", "evaluation", "registry", "training"})
"""Parts that are real here, and that may still be switched off in the app."""
PLAYED = frozenset({"compute", "serving"})

models = {"address": ""}


class ModelServer(serving.FakeServing):
    """Says that a version runs, and names the server in the test that answers for it."""

    def start(self, model_ref: ModelRef, purpose: Purpose) -> Endpoint:
        endpoint = replace(super().start(model_ref, purpose), base_url=models["address"])
        self.servers[endpoint.id] = endpoint
        return endpoint


def give_files_to_the_student(folder: Path) -> None:
    weights = b"SAMPLE weights, made up for a test"
    (folder / "model.safetensors").write_bytes(weights)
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
            weights_digest=sha256(weights).hexdigest(),
        )

    files.local = local


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        patch.object(compute, "FakeCompute", live.QuickCompute),
        patch.object(serving, "FakeServing", ModelServer),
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
        student = Path(folder) / "student"
        student.mkdir()
        give_files_to_the_student(student)
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        print(json.dumps({"url": url, "token": settings.token}), flush=True)
        for order in sys.stdin:
            _, models["address"] = order.split()
            print("done", flush=True)
        server.should_exit = True
        thread.join(30)


if __name__ == "__main__":
    main()

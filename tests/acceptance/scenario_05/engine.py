"""The engine of the scenarios 5 and 6: `python engine.py`. `own-engine.ts` starts it.

It is the real engine. No scenario of ours needs a graphics card, so the models, the training and
the model server are stand-ins, see `tests/api/live.py`. This file plans the results: which made-up
case each made-up version gets wrong. Everything after an answer is real: the grades, the numbers,
the rules and the release.

It prints one line about itself, see `about`, and stops when its standard input ends.
"""

from __future__ import annotations

import errno
import importlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, BinaryIO
from unittest.mock import patch

import httpx
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.contracts.security import Right
from nx_engine.core import disks, registry
from nx_engine.modules.security.identity import rights

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))
live = importlib.import_module("live")

PLAN = json.loads(Path(__file__).with_name("results.json").read_text("utf-8"))
"""What the versions of a model line get wrong, by the names of the line and of the version."""


def says(request: GenerateRequest) -> str:
    wrong: list[int] = []
    with suppress(RegistryError):  # Only a trained version has a plan.
        version = registry.get(Registry).get(request.version_id or request.model_id)
        line = registry.get(Projects).get_line(version.line_id)
        wrong = PLAN["wrong_cases"].get(f"{line.name}, {version.name}", [])
    case = re.search(r"SAMPLE claim (\d+):", request.messages[-1].content)
    return "other" if case and int(case[1]) in wrong else live.answer(request)


def about(engine: Any, full_disk: Path) -> dict[str, Any]:
    signed_in = {"Authorization": f"Bearer {engine.token}"}
    # The engine needs several seconds to describe its 900 routes for the first time.
    api = httpx.get(f"{engine.url}/api/v1/openapi.json", headers=signed_in, timeout=60).json()
    return {
        "url": engine.url,
        "token": engine.token,
        # While this file is there, every new file of the workspace meets a full disk.
        "full_disk": str(full_disk),
        # The routes for people who may approve. A new one could be a new way to a release.
        "approving": [
            f"{method} {path}"
            for method, path, need in rights.needs(api["paths"], rights.written_down())
            if need is not None and need.right is Right.APPROVE and method != "GET"
        ],
    }


@contextmanager
def disk_that_fills_up(full_disk: Path) -> Iterator[None]:
    sync = disks.sync

    def sync_if_there_is_room(opened: BinaryIO) -> None:
        if full_disk.exists():
            raise OSError(errno.ENOSPC, "No space left on device")
        sync(opened)

    with patch.object(disks, "sync", sync_if_there_is_room):
        yield


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        disk_that_fills_up(full_disk := Path(folder) / "the disk is full"),
        live.running(Path(folder), says=says, real={"serving", "router"}) as engine,
    ):
        print(json.dumps(about(engine, full_disk)), flush=True)
        sys.stdin.read()


if __name__ == "__main__":
    main()

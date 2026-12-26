"""The engine of `keyboard-path.browser.ts` and `guide.browser.ts`: `python path_engine.py`.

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
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from nx_engine.contracts.compute import ComputeRun
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.core.types import utc_now
from nx_engine.modules.projects.sample import THINGS

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests" / "api"))
live = importlib.import_module("live")


class Punctual(live.QuickCompute):  # type: ignore[misc, name-defined]
    """The stand-in ends each run on a fixed day in the past. The guide and the pipeline would then
    call a new training older than its dataset, and ask for it again."""

    def finish(self, run_id: str, *args: Any, **more: Any) -> ComputeRun:
        ended: ComputeRun = super().finish(run_id, *args, **more)
        self.runs[run_id] = now = replace(ended, ended_at=utc_now())
        return now


def answer(request: GenerateRequest) -> str:
    """The made-up models know the claims of the practice project too, so its version passes."""
    question = request.messages[-1].content
    known = (kind for thing, kind in THINGS if f"one {thing} in" in question)
    return next(known, None) or str(live.answer(request))


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="nx path é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        patch.object(live, "QuickCompute", Punctual),
        live.running(Path(folder), says=answer) as engine,
    ):
        sys.stdout.write(json.dumps({"url": engine.url, "token": engine.token}) + "\n")
        sys.stdout.flush()
        sys.stdin.read()


if __name__ == "__main__":
    main()

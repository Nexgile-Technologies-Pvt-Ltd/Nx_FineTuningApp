"""The engine of the scenarios 5 and 6: `python engine.py`. `own-engine.ts` starts it.

It is the real engine. No scenario of ours needs a graphics card, so the models, the training and
the model server are stand-ins, see `tests/api/live.py`. This file plans the results: which made-up
case each made-up version gets wrong. Everything after an answer is real: the grades, the numbers,
the rules and the release.

It prints one line with its address, and stops when its standard input ends.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.core import registry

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


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        live.running(Path(folder), says=says, real_serving=True) as engine,
    ):
        print(json.dumps({"url": engine.url, "token": engine.token}), flush=True)
        sys.stdin.read()


if __name__ == "__main__":
    main()

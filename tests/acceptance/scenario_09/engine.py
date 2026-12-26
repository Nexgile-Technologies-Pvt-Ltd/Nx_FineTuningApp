"""The engine of scenario 9: `python engine.py`. `../support/own-engine.ts` starts it.

It is the real engine. The models, the training and the documents are stand-ins, see
`tests/api/live.py`. `tasks.json` plans how many cases each option of a made-up task gets wrong.
Everything after an answer is real: the test, the calculation, the rules and the launch.

It prints one line with its address. Then it follows the orders on its standard input, answers each
with one line, and stops when the input ends:

    days 11    From now on the fit check takes the date for 11 days later.
    hold       A run that starts now stays at work, until:
    go on      It ends well.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TextIO
from unittest.mock import patch

from nx_engine import fakes
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry
from nx_engine.core.types import utc_now
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.llm import FakeLlm
from nx_engine.modules.fit import service as fit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))
live = importlib.import_module("live")

PLAN = json.loads(Path(__file__).with_name("tasks.json").read_text("utf-8"))
TASKS = PLAN["tasks"]
FIRST_CASE = 1001
"""The number of the first made-up letter. The test names the letters in this order."""

TOPICS = {"parcel": "delivery", "invoice": "billing", "password": "account"}
BETTER_PROMPT = "Answer with one of these words"
WITH_DOCUMENTS = "SAMPLE Own documents"
PASSAGE = "SAMPLE rule: each letter has one topic. The topics are delivery, billing and account."

ahead = timedelta()
"""How far the clock of the fit check is ahead."""
work = threading.Event()
"""Runs that start end only while this is set."""
work.set()


def says(request: GenerateRequest) -> str:
    question = "\n".join(message.content for message in request.messages)
    case = re.search(r"SAMPLE letter (\d+)", question)
    line = registry.get(Projects).get_line(request.context.line_id or "")
    if case is None or line.name not in TASKS:
        return str(live.answer(request))
    if request.model_id != PLAN["models"]["today"]["id"]:
        option = "smaller"
    elif PASSAGE in question:
        option = "documents"
    elif BETTER_PROMPT in question:
        option = "improved"
    else:
        option = "today"
    if int(case[1]) - FIRST_CASE < TASKS[line.name]["wrong"][option]:
        return "other"
    return next(topic for word, topic in TOPICS.items() if word in question)


class Models(FakeLlm):
    """An answer costs what `tasks.json` says for a million tokens of its model."""

    def _result(self, request: GenerateRequest, *more: Any) -> Any:
        result = super()._result(request, *more)
        price = next(it for it in PLAN["models"].values() if it["id"] == request.model_id)
        usage = result.usage
        cost = usage.input_tokens * float(price["input"])
        cost += usage.output_tokens * float(price["output"])
        return replace(result, cost_micros=round(cost))


class Documents(FakeCuration):
    """One project has a made-up document. The others have none."""

    def __init__(self) -> None:
        super().__init__([])

    def _matches(self, filter: Any) -> list[Any]:
        project = registry.get(Projects).get(filter.project_id)
        if project.name == WITH_DOCUMENTS and not self._chunks:
            chunk = make_chunk(PASSAGE, project_id=project.id)
            self._chunks, self._by_id = (chunk,), {chunk.id: chunk}
        return list(super()._matches(filter))


class Compute(live.QuickCompute):  # type: ignore[misc, name-defined]
    """Can keep a run at work until the test says so."""

    def submit(self, *args: Any, **more: Any) -> Any:
        if work.is_set():
            return super().submit(*args, **more)
        started = FakeCompute.submit(self, *args, **more)

        def finish() -> None:
            work.wait()
            live.QuickCompute.submit(self, *args, **more)

        threading.Thread(target=finish, daemon=True).start()
        return started


def now() -> datetime:
    return utc_now() + ahead


def follow(order: str) -> None:
    global ahead
    match order.split():
        case ["days", days]:
            ahead = timedelta(days=int(days))
        case ["hold"]:
            work.clear()
        case ["go", "on"]:
            work.set()
        case _:
            raise ValueError(f"Unknown order: {order}")


def own_input() -> TextIO:
    """The orders. The programs that the engine starts get an empty input instead of this one: on
    Windows, a Python program does not start while another one waits for a line of its input
    (https://bugs.python.org/issue34780)."""
    orders = os.fdopen(os.dup(sys.stdin.fileno()), encoding="utf-8")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, sys.stdin.fileno())
    os.close(nothing)
    return orders


def main() -> None:
    with (
        own_input() as orders,
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        patch.object(fit, "create", lambda: fit.FitService(now=now)),
        patch.object(fakes.curation, "FakeCuration", Documents),
        patch.object(live, "QuickCompute", Compute),
        patch.object(live, "FakeLlm", Models),
        patch.object(live, "PARTS", live.PARTS | {"router", "distill"}),
        live.running(Path(folder), says=says) as engine,
    ):
        print(json.dumps({"url": engine.url, "token": engine.token}), flush=True)
        for order in orders:
            follow(order.strip())
            print("done", flush=True)


if __name__ == "__main__":
    main()

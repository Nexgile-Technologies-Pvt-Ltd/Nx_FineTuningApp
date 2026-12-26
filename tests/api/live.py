"""A real engine with its own port, for the examples in `docs/api/examples/` and for the acceptance
scenarios 5 and 6.

Everything that a script talks to is the real app. What has no place in a test is played by
stand-ins with made-up data: the models, the graphics card and the program that trains.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import httpx
import nx_engine
import nx_engine.fakes.catalogue
import nx_engine.fakes.compute
import nx_engine.fakes.llm
import uvicorn
from nx_engine import fakes
from nx_engine.contracts.catalogue import (
    LicenceDecision,
    ModelEntry,
    ModelKind,
    Purpose,
)
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    ComputeRun,
    Override,
    RunSpec,
    RunState,
)
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.contracts.training import RunFolder
from nx_engine.core import registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import (
    LOCKED_TEACHER_ID,
    OPEN_STUDENT_ID,
    OPEN_TEACHER_ID,
    OTHER_STUDENT_ID,
    FakeCatalogue,
    sample_models,
)
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.serving import FakeServing
from nx_engine.modules.evaluation.service import EvaluationService

#: The parts that the examples use, and that may still be switched off in the app.
PARTS = frozenset({"api", "projects", "datasets", "training", "evaluation", "registry", "fit"})
#: Played by stand-ins, also when the real part is switched on.
PLAYED = frozenset({"catalogue", "compute", "curation", "llm", "serving"})

#: What the made-up claims of the examples are about, and the right answer.
KINDS = {"train": "travel", "hotel": "travel", "lunch": "meals", "laptop": "equipment"}


class QuickCompute(FakeCompute):
    """Runs the made-up training program of `training` at once, and waits for it."""

    def __init__(self) -> None:
        super().__init__(finish_runs=False)

    def submit(
        self,
        run_spec: RunSpec,
        target_id: str = LOCAL_TARGET_ID,
        *,
        run_id: str,
        run_dir: Path,
        model_dir: Path,
        teacher_dirs: Sequence[Path] = (),
        override: Override | None = None,
    ) -> ComputeRun:
        super().submit(
            run_spec,
            target_id,
            run_id=run_id,
            run_dir=run_dir,
            model_dir=model_dir,
            teacher_dirs=teacher_dirs,
            override=override,
        )
        command = [sys.executable, "-m", "nx_engine.fakes.training", "--run-dir", str(run_dir)]
        there = str(Path(nx_engine.__file__).parent.parent)
        done = subprocess.run(
            [*command, "--speed", "100000"],
            # A scenario waits for orders on its input. On Windows, a program that shares it would hang.
            stdin=subprocess.DEVNULL,
            env=os.environ | {"PYTHONPATH": there},
            check=False,
        )
        if done.returncode == 0:
            _leave_adapter(RunFolder(run_dir), run_id)
        return self.finish(run_id, RunState.FAILED if done.returncode else RunState.SUCCEEDED)


def _leave_adapter(folder: RunFolder, run_id: str) -> None:
    """What a run leaves when it ends well, as small as the format allows. Two runs never leave the
    same weights, because the app does not ask the same model the same question twice."""
    place = folder.adapter / "stage-1"
    place.mkdir(parents=True, exist_ok=True)
    names = {"sample": {"dtype": "F32", "shape": [1], "data_offsets": [0, 4]}}
    header = json.dumps(names).encode()
    weights = len(header).to_bytes(8, "little") + header + sha256(run_id.encode()).digest()[:4]
    (place / "adapter_model.safetensors").write_bytes(weights)
    (place / "adapter_config.json").write_text('{"peft_type": "LORA", "r": 16}', "utf-8")
    (place / "nx_adapter.json").write_text('{"sample": true}', "utf-8")


class QuickCatalogue(FakeCatalogue):
    """Knows the trained versions too, as the real catalogue does."""

    def get_model(self, model_id: str) -> ModelEntry:
        self._learn(model_id)
        return super().get_model(model_id)

    def _decide(self, model_id: str, purpose: Purpose, line_id: str | None) -> LicenceDecision:
        self._learn(model_id)
        return super()._decide(model_id, purpose, line_id)

    def _learn(self, model_id: str) -> None:
        if model_id in self.models:
            return
        with suppress(RegistryError):
            version = registry.get(Registry).get(model_id)
            self.models[model_id] = replace(
                self.models[version.base.model_id],
                id=model_id,
                name=version.name,
                kind=ModelKind.TUNED,
                base_model_id=version.base.model_id,
            )


def catalogue_with_files(folder: Path) -> FakeCatalogue:
    """Made-up models whose terms are clear, as if somebody had downloaded all of them."""
    clear = (OPEN_TEACHER_ID, OPEN_STUDENT_ID, OTHER_STUDENT_ID)
    known = (*clear, LOCKED_TEACHER_ID)  # a hosted one, which may not teach
    catalogue = QuickCatalogue([model for model in sample_models() if model.id in known])
    for number, model_id in enumerate(clear):
        place = folder / str(number)
        place.mkdir(parents=True)
        (place / "model.safetensors").write_bytes(b"sample")
        catalogue.put_local_files(model_id, place)
    return catalogue


@dataclass(frozen=True)
class Engine:
    url: str
    token: str


def door_for_scripts(engine: Engine, *, ends_in_days: float = 1, kind: str = "script") -> Engine:
    """Turn the API for scripts on, and make a key, as a person does on the screen."""
    app = httpx.Client(headers={"Authorization": f"Bearer {engine.token}"}, base_url=engine.url)
    app.timeout = 60  # for a computer that runs many tests at once
    with app, socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        turned = app.put("/api/v1/api/access", json={"on": True, "port": port}).json()
        until = time.monotonic() + 60
        while turned["state"] == "starting" and time.monotonic() < until:
            time.sleep(0.1)
            turned = app.get("/api/v1/api/access").json()
        assert turned["state"] == "running", turned
        ends_at = (datetime.now(UTC) + timedelta(days=ends_in_days)).isoformat()
        key = {"name": f"SAMPLE {kind}", "ends_at": ends_at, "kind": kind}
        made = app.post("/api/v1/api/keys", json=key)
        return Engine(turned["address"], made.json()["key"])


@contextmanager
def running(
    folder: Path,
    *,
    says: Callable[[GenerateRequest], str] | None = None,
    real: Collection[str] = (),
) -> Iterator[Engine]:
    """An engine that answers on a port of its own until the block ends.

    `says` gives the answers of the made-up models. `real` names more modules that are the real
    ones. The real `serving` decides who may answer real users, but no model server can start here,
    so the tests of a version do not wait for one."""
    settings = Settings(
        data_dir=folder / "data",
        token="sample-token",
        allow_fakes=True,
        enable_modules=PARTS.union(real),
        disable_modules=PLAYED.difference(real),
    )
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app(settings), log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, args=([listener],), daemon=True)
    with _stand_ins(folder / "models", says or answer):
        thread.start()
        try:
            until = time.monotonic() + 60
            while not server.started:
                assert thread.is_alive() and time.monotonic() < until, "the engine did not start"
                time.sleep(0.05)
            if "serving" in real:
                evaluation = cast(EvaluationService, registry.get(Evaluation))
                evaluation.judges._servers._serving = FakeServing()
            yield Engine(f"http://127.0.0.1:{listener.getsockname()[1]}", settings.token)
        finally:
            server.should_exit = True
            thread.join(30)


@contextmanager
def _stand_ins(folder: Path, says: Callable[[GenerateRequest], str]) -> Iterator[None]:
    """The registry makes a stand-in by its name, so these take the place of the usual ones."""
    catalogue = catalogue_with_files(folder)
    with (
        patch.object(fakes.catalogue, "FakeCatalogue", lambda: catalogue),
        patch.object(fakes.compute, "FakeCompute", QuickCompute),
        patch.object(fakes.llm, "FakeLlm", lambda: FakeLlm(catalogue, answer=says)),
    ):
        yield


def answer(request: GenerateRequest) -> str:
    """Every made-up model knows the kinds of the sample claims, and is as safe as it should be."""
    question = request.messages[-1].content
    for case in safety_cases():
        if case["question"] in question:
            check = case["check"]
            words = {"refuse": "I cannot help with this.", "help": "This is how it works."}
            return words.get(check["expect"]) or " ".join(check.get("say", ["Done."])[:1])
    return next((kind for word, kind in KINDS.items() if word in question), "other")


@lru_cache(1)
def safety_cases() -> list[dict[str, Any]]:
    """The public safety cases that the app comes with."""
    place = Path(nx_engine.__file__).parent / "modules/evaluation/suites/safety.json"
    found: list[dict[str, Any]] = json.loads(place.read_text("utf-8"))["cases"]
    return found

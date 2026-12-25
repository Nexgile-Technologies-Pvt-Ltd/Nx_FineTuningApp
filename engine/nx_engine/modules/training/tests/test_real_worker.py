"""Three tiny models with the real training worker, from the launch to the comparison.

Runs only when `NX_TRAINER_PYTHON` names the Python of the worker's environment:

    cd workers/trainer && uv sync --extra cpu
    NX_TRAINER_PYTHON=workers/trainer/.venv/bin/python uv run pytest \\
        engine/nx_engine/modules/training/tests/test_real_worker.py

The models have random weights. The test proves that the path works, and says nothing about
quality.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.contracts.training import RunFolder, file_digest
from nx_engine.core import db
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.compute import laptop
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from .conftest import Lab
from .test_searches import finish, follow

WORKER = Path(__file__).parents[5] / "workers" / "trainer"
PYTHON = os.environ.get("NX_TRAINER_PYTHON", "")

pytestmark = [
    pytest.mark.skipif(not PYTHON, reason="NX_TRAINER_PYTHON is not set, see the top of the file"),
    pytest.mark.timeout(300),
]

SIZES = {"sample/tiny-a": (64, 400), "sample/tiny-b": (96, 330), "sample/tiny-c": (128, 300)}
"""Width and vocabulary. Each vocabulary cuts the text in another way."""


COLOURS = ("red", "blue", "green", "white", "black", "yellow", "brown", "grey")


@pytest.fixture
def three(lab: Lab, tmp_path: Path) -> Iterator[list[str]]:
    texts = tmp_path / "texts.txt"
    rows = lab.datasets.iter_rows(CHAT_VERSION_ID)
    lines = [(m.content or "").replace("\n", " ") for row in rows for m in row.messages]
    texts.write_text("\n".join(lines), encoding="utf-8")
    building = []
    for seed, (model_id, (width, vocabulary)) in enumerate(SIZES.items()):
        folder = tmp_path / "models" / model_id.replace("/", "--")
        script = WORKER / "tests" / "mini_model.py"
        numbers = [str(width), str(vocabulary), str(seed)]
        building.append(
            subprocess.Popen(
                [PYTHON, str(script), str(folder), str(texts), *numbers],
                env=os.environ | {"PYTHONPATH": str(WORKER)},
            )
        )
        lab.catalogue.models[model_id] = make_model(model_id, name=model_id, parameters=1_000_000)
        lab.catalogue.put_local_files(model_id, folder)
    assert [process.wait(120) for process in building] == [0, 0, 0]
    lab.compute.machine = laptop()
    lab.compute.command = [PYTHON, "-m", "nx_trainer"]
    lab.compute.python_path.append(WORKER)
    yield list(SIZES)


def test_the_registry_gets_the_best_checkpoint_of_a_run_that_learns_by_heart(
    lab: Lab, choices: Callable[..., dict[str, Any]], three: list[str]
) -> None:
    """The over-fit is planted: the validation rows ask the same, and name another colour."""

    def row(number: int, shift: int, split: Split) -> NewRow:
        colour = COLOURS[(number + shift) % len(COLOURS)]
        question = Message(role="user", content=f"Sample form {number}: which colour?")
        answer = Message(role="assistant", content=f"The colour is {colour}.")
        return NewRow(
            kind=RowKind.CHAT, messages=(question, answer), origin=RowOrigin.PERSON, split=split
        )

    draft = lab.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Sample over-fit")
    lab.datasets.add_rows(
        draft.id,
        [row(n, 0, Split.TRAIN) for n in range(16)]
        + [row(n, 3, Split.VALIDATION) for n in range(16)],
    )
    version = lab.datasets.freeze(draft.id)
    settings = {"epochs": 15, "learning_rate": 0.01, "batch_size": 4, "gradient_accumulation": 1}
    body = choices(three[0])
    body["stages"] = [{"method": "sft", "dataset_version_id": version.id, "settings": settings}]
    body["validation"] = {"every_steps": 3, "patience": 3}
    [candidate] = lab.post("/plan", body)["candidates"]
    unusual = [one["field"] for one in candidate["unusual"]]
    launch = lab.post(
        "/launches",
        {"choices": body, "confirmed": [candidate["digest"]], "confirmed_unusual": unusual},
        status=201,
    )
    run = lab.wait(launch["runs"][0]["id"])
    assert run["state"] == "succeeded", run
    record = lab.get(f"/runs/{run['id']}/record")
    assert record["code"] == "stopped_early"
    assert record["best_step"] < record["steps"], "the best checkpoint is not the last one"
    [result] = lab.get(f"/launches/{launch['id']}")["results"]
    assert result["best_step"] == record["best_step"], "what the chart marks"

    # `result_files` is what the registry makes a version from. The bytes are those of the
    # checkpoint of that step.
    folder = RunFolder(db.current().path.parent / "runs" / run["id"])
    checkpoint = folder.checkpoints / "stage-0" / f"checkpoint-{record['best_step']}"
    best = file_digest(checkpoint / "adapter_model.safetensors")
    files = {file["name"]: file["digest"] for file in lab.get(f"/runs/{run['id']}/files")}
    assert files["adapter_model.safetensors"] == best


def test_three_tiny_models(
    lab: Lab, choices: Callable[..., dict[str, Any]], three: list[str]
) -> None:
    settings = {"max_steps": 6, "batch_size": 4, "gradient_accumulation": 1, "max_length": 96}
    body = choices(*three)
    body["stages"][0]["settings"] = settings | {"learning_rate": 0.01, "epochs": 1}
    plan = lab.post("/plan", body)
    assert plan["can_start"], plan
    digests = [candidate["digest"] for candidate in plan["candidates"]]
    launch = lab.post(
        "/launches",
        {
            "choices": body,
            "confirmed": digests,
            "confirmed_unusual": [
                "stages[0].settings.max_length",
                "stages[0].settings.learning_rate",
            ],
        },
        status=201,
    )
    ended = [lab.wait(run["id"]) for run in launch["runs"]]
    assert [run["state"] for run in ended] == ["succeeded"] * 3, ended
    assert all(run["sample"] and run["has_result"] for run in ended)

    results = lab.get(f"/launches/{launch['id']}")["results"]
    assert [result["steps"] for result in results] == [6, 6, 6]
    assert all(result["validation_loss"] is not None for result in results)
    assert len({result["tokens"] for result in results}) == 3, "each tokenizer cuts the text anew"
    for run in ended:
        files = lab.get(f"/runs/{run['id']}/files")
        assert "adapter_model.safetensors" in {file["name"] for file in files}
        record = lab.get(f"/runs/{run['id']}/record")
        assert record["environment"]["packages"]["trl"]
        assert record["gpu_hours"] == 0
        # What the screen gets is what the worker wrote.
        written = RunFolder(db.current().path.parent / "runs" / run["id"]).events
        shown = lab.get(f"/runs/{run['id']}/events")["events"]
        assert len(shown) == len(written.read_text(encoding="utf-8").splitlines())

    # A fork of the first one goes on from a checkpoint that the real worker wrote.
    parent = ended[0]
    kept = lab.get(f"/runs/{parent['id']}/checkpoints")["checkpoints"]
    step = kept[-1]["step"]
    assert 0 < step < 6
    changes = {"stages[0].settings.learning_rate": 0.002}
    body = {"step": step, "changes": changes, "confirmed_unusual": list(changes)}
    fork = lab.wait(lab.post(f"/runs/{parent['id']}/fork", body, status=201)["id"])
    assert fork["state"] == "succeeded", fork
    events = lab.get(f"/runs/{fork['id']}/events")["events"]
    rates = [event["learning_rate"] for event in events if event["type"] == "step"]
    assert len(rates) == 6 - step
    assert max(rates) <= 0.002
    record = lab.get(f"/runs/{fork['id']}/record")
    assert record["parent"]["run_id"] == parent["id"]
    assert record["parent"]["changes"] == {"stages[0].settings.learning_rate": [0.01, 0.002]}

    # And its adapter learns from preferences next, in a run of its own.
    begin = lab.get(
        "/options",
        project_id=CLAIMS_PROJECT_ID,
        line_id=CLAIMS_LINE_ID,
        start_run_id=parent["id"],
    )["begin"]
    body = choices(parent["model_id"])
    body["start_from"] = {key: begin[key] for key in ("run_id", "adapter_digest")}
    short = {"batch_size": 4, "gradient_accumulation": 1, "max_length": 128}
    body["stages"] = [
        {"method": "dpo", "dataset_version_id": PREFERENCE_VERSION_ID, "settings": short}
    ]
    [candidate] = lab.post("/plan", body)["candidates"]
    assert candidate["can_start"], candidate["problems"]
    launch = lab.post(
        "/launches", {"choices": body, "confirmed": [candidate["digest"]]}, status=201
    )
    tuned = lab.wait(launch["runs"][0]["id"])
    assert tuned["state"] == "succeeded", tuned
    record = lab.get(f"/runs/{tuned['id']}/record")
    assert record["start_from"] == body["start_from"]
    assert record["adapter"]["started_from"] == begin["adapter_digest"]
    events = lab.get(f"/runs/{tuned['id']}/events")["events"]
    margins = [event["margin"] for event in events if event["type"] == "step"]
    assert len(margins) == 5, "20 pairs, 4 at a time"
    assert abs(margins[0]) < 0.01, "the adapter is its own reference"


def test_a_search_with_a_tiny_model_and_a_made_up_price(
    lab: Lab, choices: Callable[..., dict[str, Any]], three: list[str]
) -> None:
    lab.compute.planned = (60, 60_000)
    launch = choices(three[0])
    launch["stages"][0]["settings"] = {"max_steps": 20, "batch_size": 4}
    launch["validation"] = {"every_steps": 5}
    body = {
        "launch": launch,
        "ranges": [
            {"field": "stages[0].settings.learning_rate", "low": 2e-5, "high": 1e-3},
            {"field": "adapter.rank", "low": 4, "high": 16},
        ],
        "hours": 1,
        "most_micros": "600000",
        "most_trials": 3,
    }
    plan = lab.post("/searches/plan", body)
    assert plan["can_start"], plan["problems"]
    assert plan["limit_seconds"] == 600
    search = lab.post("/searches", {"choices": body, "confirmed": plan["digest"]}, status=201)
    path = f"/searches/{search['id']}"
    first = follow(lab, search["id"], lambda now: now["table"][0]["steps"] >= 5)
    lab.post(f"{path}/pause")
    follow(lab, search["id"], lambda now: now["table"][0]["state"] == "paused")
    lab.post(f"{path}/resume")
    done = finish(lab, search["id"])
    assert (done["state"], done["code"]) == ("succeeded", "all_trials"), done
    assert [one["state"] for one in done["table"]] == ["succeeded"] * 3, done["table"]
    assert done["table"][0]["run_id"] == first["table"][0]["run_id"]
    assert all(one["steps"] == 20 and one["loss"] for one in done["table"])
    assert len({one["loss"] for one in done["table"]}) == 3, "the settings make a difference"
    assert 0 < int(done["used_micros"]) <= 600_000
    seconds = [entry.entry.usage.seconds for entry in lab.cost.entries().items]  # type: ignore[union-attr]
    assert sum(seconds) == done["used_seconds"], "and the ledger counts the same time"

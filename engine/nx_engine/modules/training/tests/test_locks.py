"""The rows, checkpoints and adapters of a run that has ended are locked (DSK-12, #14 dev200)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.training import RewardSample, RunFolder
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.fakes.security import FakeWorkspaceFiles

from ..locks import LOCKED, files_in, lock_run, parts_of, read_file, unlock_run
from ..service import service
from .conftest import Lab
from .test_launch import start
from .worker_compute import TINY_ID

Make = Callable[..., dict[str, Any]]


def plain(folder: RunFolder) -> list[Path]:
    """The files that anybody can read."""
    found = [path for part in parts_of(folder) if part.is_dir() for path in part.rglob("*")]
    return [path for path in found if path.is_file() and not path.name.endswith(LOCKED)]


def locked(folder: RunFolder) -> list[Path]:
    return [path for part in parts_of(folder) for path in part.rglob(f"*{LOCKED}")]


def ended_run(lab: Lab, choices: Make) -> tuple[dict[str, Any], RunFolder]:
    run = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    assert run["state"] == "succeeded"
    return run, service().folder(run["id"])


def test_a_run_that_ended_locks_what_holds_the_documents(lab: Lab, choices: Make) -> None:
    run, folder = ended_run(lab, choices)
    assert not plain(folder)
    places = {path.relative_to(folder.path).parts[0] for path in locked(folder)}
    assert places == {"data", "checkpoints", "adapter"}
    # The logs stay readable: numbers, ids and the words of the worker.
    assert json.loads(folder.record.read_bytes())["run_id"] == run["id"]
    assert folder.events.read_text("utf-8").startswith("{")
    # The app still reads them, through the key of the project.
    assert run["has_adapter"]
    assert lab.get(f"/runs/{run['id']}/checkpoints")["checkpoints"]
    files = service().files_of_project(CLAIMS_PROJECT_ID)
    rows = [read_file(files, path) for path in files_in(folder.data)]
    assert rows and all(rows)
    with pytest.raises(ValueError, match="changed"):
        service().files_of_project("another-project").reader(
            locked(folder)[0].open("rb"), locked(folder)[0].name.removesuffix(LOCKED)
        ).read()


def test_the_engine_locks_what_a_power_cut_left_readable(lab: Lab, choices: Make) -> None:
    _, done = ended_run(lab, choices)
    files = service().files_of_project(CLAIMS_PROJECT_ID)
    unlock_run(files, done)  # as if the power went off before the lock
    assert plain(done) and not locked(done)
    lab.compute.speed = 1.0  # it does not end by itself during the test
    going = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"], ("running",))
    going_folder = service().folder(going["id"])
    service().lock_ended_runs()
    assert locked(done) and not plain(done)
    assert plain(going_folder) and not locked(going_folder), "its worker still needs them"
    lab.post(f"/runs/{going['id']}/cancel")
    assert lab.wait(going["id"])["state"] == "cancelled"
    assert not plain(going_folder)


def test_a_failed_run_goes_on_in_its_own_folder_and_locks_it_again(lab: Lab, choices: Make) -> None:
    lab.compute.scenarios[TINY_ID] = "crashed"
    run = lab.wait(start(lab, choices(TINY_ID))["runs"][0]["id"])
    assert run["state"] == "failed"
    folder = service().folder(run["id"])
    assert locked(folder) and not plain(folder)
    arguments = lab.compute.arguments[run["id"]]
    lab.compute.arguments[run["id"]] = ["healthy" if a == "crashed" else a for a in arguments]
    lab.post(f"/runs/{run['id']}/resume")
    ended = lab.wait(run["id"])
    assert ended["state"] == "succeeded", ended
    assert ended["has_adapter"]
    assert locked(folder) and not plain(folder)


def test_a_folder_that_cannot_be_locked_does_not_stop_the_end(
    lab: Lab, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_self: FakeWorkspaceFiles, _folder: Path) -> None:
        raise OSError("The disk is full.")

    with monkeypatch.context() as patch:
        patch.setattr(FakeWorkspaceFiles, "lock_folder", refuse)
        run, folder = ended_run(lab, choices)
    assert plain(folder), "it stays readable until the next start of the engine"
    assert lab.get(f"/runs/{run['id']}")["has_result"]
    service().lock_ended_runs()
    assert locked(folder) and not plain(folder)


def test_the_answers_of_reinforcement_tuning_are_locked_and_still_shown(
    lab: Lab, choices: Make
) -> None:
    run, folder = ended_run(lab, choices)
    assert lab.get(f"/runs/{run['id']}/samples") == [], "no reinforcement, no answers"
    files = service().files_of_project(CLAIMS_PROJECT_ID)
    unlock_run(files, folder)
    made_up = RewardSample(
        stage=0,
        step=1,
        question="Sample form 1: which colour?",
        answer="The colour is red.",
        reference="The colour is red.",
        passed=True,
        tokens=6,
    )
    folder.samples.parent.mkdir(parents=True, exist_ok=True)
    # The worker can be stopped in the middle of a line.
    folder.samples.write_text(made_up.model_dump_json() + '\n{"stage": 0, "st', "utf-8")
    lock_run(files, folder)
    assert not folder.samples.exists() and next(folder.rewards.glob(f"*{LOCKED}"))
    shown = lab.get(f"/runs/{run['id']}/samples")
    assert [one["answer"] for one in shown] == ["The colour is red."]

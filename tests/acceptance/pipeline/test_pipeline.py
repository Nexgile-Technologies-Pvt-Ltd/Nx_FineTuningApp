"""The sample pipeline `release-check.yml`, run step by step as a build server does it (E16.11, EVL-13).

The engine is a real one. The models, the graphics card and the program that trains are stand-ins with
made-up data, see `tests/api/live.py`. A version that is in `WRONG` gives a wrong answer to every claim.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from nx_engine.contracts.llm import GenerateRequest

ROOT = Path(__file__).parents[3]
SDK = ROOT / "sdk"
CLAIMS = ROOT / "docs/api/examples/sample-claims.jsonl"
PIPELINE = Path(__file__).with_name("release-check.yml")

sys.path.insert(0, str(ROOT / "tests/api"))
live = importlib.import_module("live")

BASH = shutil.which("bash")
HAS_COMMAND = '"check"' in (SDK / "nx_finetuning/cli.py").read_text("utf-8")
pytestmark = [
    pytest.mark.skipif(BASH is None, reason="the steps of the pipeline need bash"),
    pytest.mark.skipif(not HAS_COMMAND, reason="waits for the command `nxft check`, see #21"),
]

WRONG: set[str] = set()


def says(request: GenerateRequest) -> str:
    is_claim = "SAMPLE claim" in request.messages[-1].content
    is_wrong = {request.version_id, request.model_id} & WRONG
    return "other" if is_claim and is_wrong else str(live.answer(request))


@dataclass(frozen=True)
class Line:
    """A model line with a test set and two trained versions that nobody has tested."""

    nx: Any
    person: Any
    env: dict[str, str]
    project_id: str
    line_id: str
    good: str
    bad: str
    third: str


@pytest.fixture(scope="module")
def line(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Line]:
    folder = tmp_path_factory.mktemp("pipeline")
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(SDK))
        client = importlib.import_module("nx_finetuning").Client
        with live.running(folder, says=says) as engine:
            door = live.door_for_scripts(engine)
            nx = client(door.url, key=door.token)
            # What a person does on the screens takes the way of the screens, and not the one of scripts.
            person = client(engine.url, key=engine.token)
            yield _prepare(nx, person, {**os.environ, **_command_line(folder / "bin", door)})


def _command_line(folder: Path, door: Any) -> dict[str, str]:
    """`nxft` as an installed package has it, and the variables of the build server."""
    folder.mkdir()
    command = folder / "nxft"
    command.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m nx_finetuning "$@"\n', "utf-8")
    command.chmod(0o755)
    return {
        "PATH": os.pathsep.join([str(folder), os.environ["PATH"]]),
        "PYTHONPATH": str(SDK),
        "PYTHONIOENCODING": "utf-8",
        "NX_API_URL": door.url,
        "NX_API_KEY": door.token,
        "GITHUB_RUN_ID": "4711",
        "GITHUB_REPOSITORY": "sample/claims",
    }


def _prepare(nx: Any, person: Any, env: dict[str, str]) -> Line:
    owner = "Sample Owner"
    project = nx.projects.create("SAMPLE Claims in a pipeline", owner=owner)["id"]
    line = nx.lines.create(project, "Claims", task="Say which kind of cost a claim is", owner=owner)
    shares = {"train": 65, "validation": 10, "test": 25}
    dataset = nx.datasets.from_file(
        line["id"], CLAIMS, written_by="people", licence="own", shares=shares
    )
    _overrule_the_fit_check(person, line["id"])
    versions = [_train(nx, person, project, line["id"], dataset["id"]) for _ in range(3)]
    nx.tests.compare_with(line["id"], nx.tests.choices(line["id"])["models"][0]["model_id"])
    nx.tests.set_from_dataset(dataset["id"])
    nx.tests.safety_set(line["id"])
    WRONG.add(versions[1])
    return Line(nx, person, env, project, line["id"], *versions)


def _overrule_the_fit_check(person: Any, line_id: str) -> None:
    names = ("narrowness", "facts", "form", "citation", "per_person", "rules")
    answers = {"line_id": line_id, "answers": dict.fromkeys(names, "unknown")}
    person.call("POST", "/fit/verdicts", answers)
    ends_on = str((datetime.now(UTC) + timedelta(days=7)).date())
    why = {"kind": "other", "reason": "Made-up data for a test", "ends_on": ends_on}
    person.call("POST", "/fit/overrides", {"line_id": line_id, "approver": "Sample Owner", **why})


def _train(nx: Any, person: Any, project: str, line: str, dataset: str) -> str:
    needed = importlib.import_module("nx_finetuning").DecisionNeeded
    try:
        return str(nx.training.run(line, dataset, wait_for_decision=False)["id"])
    except needed:
        [question] = person.decisions.list(project)
        whole = person.decisions.get(question["id"])
        person.decisions.decide(whole, approve=True, reason="Made-up data for a test")
        return str(nx.training.run(line, dataset, wait_for_decision=False)["id"])


# --- The build server -----------------------------------------------------


def steps() -> list[tuple[str, str]]:
    """The commands of the pipeline. It leaves out only the installation, which needs the file that
    the app saves."""
    [job] = yaml.safe_load(PIPELINE.read_text("utf-8"))["jobs"].values()
    found = [(step["name"], step["run"]) for step in job["steps"] if "run" in step]
    assert found[0][0] == "Install the command line tool"
    return found[1:]


@dataclass(frozen=True)
class Build:
    steps: tuple[str, ...]
    """The steps that ran."""
    code: int
    said: str


def build(line: Line, version_id: str) -> Build:
    """Runs the steps with the shell of GitHub Actions, and stops at the first that fails."""
    assert BASH
    ran: list[str] = []
    said = ""
    for name, command in steps():
        done = subprocess.run(
            [BASH, "-e", "-c", command],
            env={**line.env, "VERSION_ID": version_id},
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        ran.append(name)
        said += done.stdout + done.stderr
        if done.returncode:
            return Build(tuple(ran), done.returncode, said)
    return Build(tuple(ran), 0, said)


def runs_of(line: Line, version_id: str) -> list[dict[str, Any]]:
    found = line.nx.pages("/evaluation/runs", line_id=line.line_id, version_id=version_id)
    return [entry["run"] for entry in found]


def releases(line: Line) -> list[str]:
    """The questions about a release that wait for a person."""
    gates = line.nx.decisions.list(line.project_id)
    return [gate["title"] for gate in gates if gate["kind"] == "promotion"]


# --- The pipeline ---------------------------------------------------------


def test_a_version_that_does_not_pass_stops_the_pipeline(line: Line) -> None:
    done = build(line, line.bad)
    assert (done.steps, done.code) == (("Test the version",), 1), done.said
    assert "not_passed" in done.said
    assert releases(line) == []
    # An answer from an earlier run of the same build is no way around it.
    assert build(line, line.bad).code == 1
    assert len(runs_of(line, line.bad)) == 2


def test_two_builds_of_one_version_share_its_tests_and_both_go_on(line: Line) -> None:
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: build(line, line.good), range(2))
    for done in (first, second):
        assert done.code == 0, done.said
        assert done.steps == ("Test the version", "Ask for the release")
    assert len(runs_of(line, line.good)) == 2, (
        "one with the test set, and one with the safety cases"
    )
    [question] = releases(line)
    assert line.nx.versions.get(line.good)["name"] in question
    log = json.dumps(list(line.person.pages("/security/activity")))
    assert "Build 4711 of sample/claims" in log


def test_a_build_that_ended_too_early_asks_again_later(line: Line) -> None:
    _, command = steps()[0]
    env = {**line.env, "VERSION_ID": line.third}
    assert BASH
    early = subprocess.run(
        [BASH, "-e", "-c", f"{command} --start-only"], env=env, timeout=60, check=False
    )
    assert early.returncode == 0
    begun = {run["id"] for run in runs_of(line, line.third)}
    assert len(begun) == 2
    assert build(line, line.third).code == 0
    assert {run["id"] for run in runs_of(line, line.third)} == begun

"""Copies of runs in MLflow and in Weights & Biases.

With `NX_MLFLOW=<the program mlflow>` each test for MLflow also runs with a real server on this computer.
"""

from __future__ import annotations

import os
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from nx_engine.contracts.evaluation import Evaluation, GateStatus, Subject
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.contracts.training import Run, RunState, StepEvent, Training, ValidationEvent
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.core.types import utc_now
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import FakeRegistry, sample_new_version
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.training import FakeTraining, Scenario, sample_events, sample_spec
from nx_engine.modules.api.run_copies import mlflow, wandb
from nx_engine.modules.api.run_copies.facts import ready, settings_of
from nx_engine.modules.api.run_copies.sender import Sender
from nx_engine.modules.api.run_copies.targets import (
    AddressNotAllowedError,
    OutsideNotConfirmedError,
    RunCopyParts,
    RunTarget,
    TargetInvalidError,
    TargetWanted,
    clean_address,
    clean_place,
)
from nx_engine.modules.api.run_copies.tool import Kind, Trouble, own_names
from nx_engine.modules.api.service import service

from .run_tools import MlflowStandIn, RunTool, WandbStandIn, basic, bearer

KEY = "made-up-key-for-tests-000000000000000000"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    played = {"projects", "training", "evaluation", "registry"}
    return replace(settings, disable_modules=settings.disable_modules | played)


class Clock:
    def __init__(self) -> None:
        self.seconds = 0.0

    def now(self) -> datetime:
        return utc_now() + timedelta(seconds=self.seconds)


@dataclass
class World:
    """The app with a training that is played, and a sender whose clock the test moves."""

    sender: Sender
    training: FakeTraining
    clock: Clock

    def launch(self, *, preferences: bool = False) -> Run:
        return self.training.launch(
            sample_spec(preferences=preferences),
            project_id=CLAIMS_PROJECT_ID,
            line_id=CLAIMS_LINE_ID,
        )

    def send_to(self, tool: Kind, address: str, **more: Any) -> RunTarget:
        wanted: dict[str, Any] = {
            "place": "Claims" if tool is Kind.MLFLOW else "data-team/claims",
            "key": KEY if tool is Kind.WANDB else None,
            "allow_address": True,
            "earlier_runs": True,
        }
        return self.sender.targets.save(
            CLAIMS_PROJECT_ID, TargetWanted(tool=tool, address=address, **(wanted | more))
        )

    def after(self, seconds: float) -> None:
        self.clock.seconds += seconds
        self.sender.look()

    @property
    def target(self) -> RunTarget:
        return self.sender.targets.need(CLAIMS_PROJECT_ID)


@pytest.fixture
def world(workspace: object) -> World:
    service().sender.close()  # the test decides when the app looks
    clock = Clock()
    training = FakeTraining(speed=1.0, clock=lambda: clock.seconds)
    registry.current().provide(Training, training)
    registry.current().provide(Registry, FakeRegistry(samples=False))
    return World(Sender(clock.now), training, clock)


# --- MLflow, played and real ------------------------------------------------------------------


@dataclass
class Mlflow:
    """What a person sees in MLflow, read over its own API."""

    address: str
    played: MlflowStandIn | None = None

    def ask(self, path: str, **body: Any) -> dict[str, Any]:
        url = f"{self.address}/api/2.0/mlflow/{path}"
        answer = (
            httpx.post(url, json=body) if body else httpx.get(url)
        )  # egress: a test on this computer
        answer.raise_for_status()
        found: dict[str, Any] = answer.json()
        return found

    def runs(self, run: Run) -> list[str]:
        """The IDs of all runs there that stand for this run."""
        place = self.ask("experiments/get-by-name?experiment_name=Claims")["experiment"]
        found = self.ask(
            "runs/search",
            experiment_ids=[place["experiment_id"]],
            filter=f"tags.`nx.run_id` = '{run.id}'",
        )
        return [it["info"]["run_id"] for it in found.get("runs", [])]

    def data(self, run: Run) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
        """What the run is, its settings and its tags."""
        [run_id] = self.runs(run)
        found = self.ask(f"runs/get?run_id={run_id}")["run"]
        params, tags = (
            {it["key"]: it["value"] for it in found["data"].get(name, [])}
            for name in ("params", "tags")
        )
        return found["info"], params, tags

    def points(self, run: Run, name: str) -> list[tuple[int, float]]:
        [run_id] = self.runs(run)
        found = self.ask(f"metrics/get-history?run_id={run_id}&metric_key={name}")
        return sorted((int(it.get("step", 0)), it["value"]) for it in found.get("metrics", []))


@contextmanager
def real_mlflow(program: str, folder: Path) -> Iterator[str]:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    command = [program, "server", "--host", "127.0.0.1", "--port", str(port), "--workers", "1"]
    command += ["--backend-store-uri", f"sqlite:///{(folder / 'mlflow.db').as_posix()}"]
    with (folder / "mlflow.log").open("wb") as output:
        started = subprocess.Popen(
            command, cwd=folder, stdout=output, stderr=output, env=dict(os.environ)
        )
    address = f"http://127.0.0.1:{port}"
    try:
        for _ in range(240):
            try:
                if httpx.get(f"{address}/health").is_success:  # egress: a test on this computer
                    break
            except httpx.HTTPError:
                time.sleep(0.25)
        yield address
    finally:
        started.terminate()
        started.wait(20)


@pytest.fixture(scope="module")
def running_mlflow(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    program = os.environ.get("NX_MLFLOW")
    if not program:
        pytest.skip("not run: needs a real MLflow, see NX_MLFLOW in docs/decisions/E21.3.md")
    with real_mlflow(program, tmp_path_factory.mktemp("mlflow")) as address:
        yield address


@pytest.fixture(params=["played", "real"])
def mlflow_server(request: pytest.FixtureRequest) -> Iterator[Mlflow]:
    if request.param == "real":
        yield Mlflow(request.getfixturevalue("running_mlflow"))
        return
    with MlflowStandIn().running() as tool:
        assert isinstance(tool, MlflowStandIn)
        yield Mlflow(tool.address, tool)


@pytest.fixture
def played_mlflow() -> Iterator[MlflowStandIn]:
    with MlflowStandIn().running() as tool:
        assert isinstance(tool, MlflowStandIn)
        yield tool


@pytest.fixture
def wandb_server() -> Iterator[WandbStandIn]:
    with WandbStandIn().running() as tool:
        assert isinstance(tool, WandbStandIn)
        tool.authorization = basic("api", KEY)
        yield tool


def in_the_app(
    world: World, run: Run, kind: type[StepEvent | ValidationEvent], value: str, stage: int = 0
) -> list[tuple[int, float]]:
    """The points that the app shows."""
    return [
        (event.step, getattr(event, value))
        for event in world.training.events(run.id)
        if isinstance(event, StepEvent | ValidationEvent)
        and isinstance(event, kind)
        and event.stage == stage
        and getattr(event, value) is not None
    ]


# --- criterion 1: the numbers are the same ------------------------------------------------------


def test_the_numbers_in_mlflow_are_those_of_the_app(world: World, mlflow_server: Mlflow) -> None:
    run = world.launch()
    world.send_to(Kind.MLFLOW, mlflow_server.address)
    for _ in range(12):
        world.after(30)
    world.after(3600)
    assert world.training.get_run(run.id).state is RunState.SUCCEEDED
    for name in ("loss", "learning_rate", "grad_norm", "tokens", "tokens_per_second", "epoch"):
        shown = in_the_app(world, run, StepEvent, name)
        assert len(shown) == 60
        assert mlflow_server.points(run, f"train/{name}") == shown
    checks = in_the_app(world, run, ValidationEvent, "loss")
    assert checks
    assert mlflow_server.points(run, "validation/loss") == checks
    info, params, tags = mlflow_server.data(run)
    assert info["status"] == "FINISHED"
    assert info["run_name"] == "Sample run (made-up data)"
    assert params["stage_1_learning_rate"] == "0.0002"
    assert params == {
        name: str(value).lower() if isinstance(value, bool) else str(value)
        for name, value in settings_of(run).items()
    }
    assert tags["nx.model_line_id"] == CLAIMS_LINE_ID
    [copy] = world.sender.copies(CLAIMS_PROJECT_ID)
    assert copy.is_complete
    assert copy.points > 60 * 6
    assert copy.url.startswith(f"{mlflow_server.address}/#/experiments/")
    assert world.target.problem is None


def test_each_stage_keeps_its_own_steps(world: World, mlflow_server: Mlflow) -> None:
    run = world.launch(preferences=True)
    world.send_to(Kind.MLFLOW, mlflow_server.address)
    world.after(7200)
    for stage in (0, 1):
        shown = in_the_app(world, run, StepEvent, "loss", stage)
        assert len(shown) == 60
        assert mlflow_server.points(run, f"stage_{stage + 1}/train/loss") == shown
    margin = in_the_app(world, run, StepEvent, "margin", 1)
    assert mlflow_server.points(run, "stage_2/train/margin") == margin


def test_the_numbers_in_weights_and_biases_are_those_of_the_app(
    world: World, wandb_server: WandbStandIn
) -> None:
    run = world.launch(preferences=True)
    world.send_to(Kind.WANDB, wandb_server.address)
    for _ in range(12):
        world.after(60)
    world.after(7200)
    there = wandb_server.runs[run.id]
    lines = there["files"]["wandb-history.jsonl"]
    for stage in (0, 1):
        for kind, part in ((StepEvent, "train"), (ValidationEvent, "validation")):
            name = f"stage_{stage + 1}/{part}/loss"
            shown = [
                (it["step"], it[name]) for it in lines if it["stage"] == stage + 1 and name in it
            ]
            assert shown == in_the_app(world, run, kind, "loss", stage)
    steps = [it["_step"] for it in lines]
    assert steps == sorted(set(steps)), "the steps there only go up"
    assert steps == list(range(1, 121)), "a check stands in the line of its step"
    [summary] = there["files"]["wandb-summary.json"]
    assert summary["stage_2/train/loss"] == lines[-1]["stage_2/train/loss"]
    assert summary["nx_state"] == "succeeded"
    assert there["state"] == "finished"
    assert there["config"]["stage_1_learning_rate"] == {"value": 0.0002}
    assert there["config"]["adapter_rank"] == {"value": 16}
    [copy] = world.sender.copies(CLAIMS_PROJECT_ID)
    assert copy.url == f"{wandb_server.address}/data-team/claims/runs/{run.id}"


def test_a_run_with_one_stage_has_the_steps_of_the_app(
    world: World, wandb_server: WandbStandIn
) -> None:
    run = world.launch()
    world.send_to(Kind.WANDB, wandb_server.address)
    world.after(3600)
    lines = wandb_server.runs[run.id]["files"]["wandb-history.jsonl"]
    assert [(it["_step"], it["train/loss"]) for it in lines] == in_the_app(
        world, run, StepEvent, "loss"
    )


def test_the_results_of_the_tests_follow_when_the_tests_have_ended(
    world: World, mlflow_server: Mlflow
) -> None:
    run = world.launch()
    world.send_to(Kind.MLFLOW, mlflow_server.address)
    world.after(3600)
    assert mlflow_server.points(run, "result/steps") == [(0, 60)]
    version = registry.get(Registry).register(sample_new_version(run.id, CLAIMS_LINE_ID))
    evaluation = registry.get(Evaluation)
    evaluation.set_result(version.id, passed=180, cases=200)  # type: ignore[attr-defined]
    evaluation.set_gate(version.id, GateStatus.NOT_PASSED)  # type: ignore[attr-defined]
    [test_set, *_] = evaluation.list_test_sets(CLAIMS_LINE_ID)
    test = evaluation.run(test_set.id, Subject.version(version.id))
    assert test.score
    world.sender._again()  # what the event of `evaluation` does
    world.after(15)
    name = f"test/{mlflow.clean_name(test_set.name)}/passed_rate"
    assert mlflow_server.points(run, name) == [(0, test.score.rate)]
    _, _, tags = mlflow_server.data(run)
    assert tags["nx.model_version"] == version.id
    assert tags["nx.result.release_rules"] == "not_passed"


# --- criterion 2: no texts ------------------------------------------------------------------------


def test_no_text_of_a_document_a_prompt_or_an_answer_is_sent(
    world: World, played_mlflow: MlflowStandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each text that the training program writes is a trap here. None of them may arrive."""
    trap = "Mrs Example, claim 4711: the water came through the roof"

    def events_with_traps(run_id: str, *, after_seq: int = 0) -> Any:
        found = FakeTraining.events(world.training, run_id, after_seq=after_seq)
        return [
            event.model_copy(
                update=dict.fromkeys(event.model_fields_set & {"message", "next_step"}, trap)
            )
            for event in found
        ]

    monkeypatch.setattr(world.training, "events", events_with_traps)
    record = FakeTraining.record

    def record_with_traps(run_id: str) -> Any:
        found = record(world.training, run_id)
        return found and found.model_copy(update={"message": trap})

    monkeypatch.setattr(world.training, "record", record_with_traps)
    world.launch()
    world.send_to(Kind.MLFLOW, played_mlflow.address)
    world.after(3600)
    assert any(path.endswith("log-batch") for path, _ in played_mlflow.requests)
    assert trap not in played_mlflow.everything


def test_the_user_chooses_what_is_sent(world: World, played_mlflow: MlflowStandIn) -> None:
    nothing = RunCopyParts(settings=False, metrics=False, results=False, links=False)
    world.launch()
    world.send_to(Kind.MLFLOW, played_mlflow.address, sends=nothing)
    world.after(3600)
    [run] = played_mlflow.runs.values()
    assert run["status"] == "FINISHED"
    assert run["params"] == run["metrics"] == {}
    assert run["tags"].keys() == {"nx.run_id", "nx.state"}
    # The rest follows when the user wants it after all.
    world.send_to(Kind.MLFLOW, played_mlflow.address, sends=RunCopyParts(links=False))
    world.sender._looked_at.clear()
    world.after(1)
    assert len(run["metrics"]["train/loss"]) == 60
    assert run["params"]
    assert "nx.model_line" not in run["tags"]


def test_earlier_runs_stay_here_unless_the_user_wants_them(
    world: World, played_mlflow: MlflowStandIn
) -> None:
    world.launch()
    world.after(3600)
    world.send_to(Kind.MLFLOW, played_mlflow.address, earlier_runs=False)
    world.after(1)
    assert not played_mlflow.runs
    world.send_to(Kind.MLFLOW, played_mlflow.address, earlier_runs=True)
    world.after(1)
    assert len(played_mlflow.runs) == 1


# --- criterion 3: the rule for outgoing connections ---------------------------------------------------


def test_nothing_is_sent_to_an_address_that_nobody_allowed(
    world: World, played_mlflow: MlflowStandIn
) -> None:
    world.launch()
    with pytest.raises(AddressNotAllowedError):
        world.send_to(Kind.MLFLOW, played_mlflow.address, allow_address=False)
    world.send_to(Kind.MLFLOW, played_mlflow.address)
    world.after(60)
    arrived = len(played_mlflow.requests)
    assert arrived
    egress = registry.get(Security).egress
    for rule in egress.rules():
        egress.take_back(rule.id)
    world.after(60)
    assert len(played_mlflow.requests) == arrived
    problem = world.target.problem
    assert problem
    assert problem.trouble is Trouble.ADDRESS
    assert "Nobody has allowed" in problem.detail


def test_the_address_is_closed_again_with_the_last_project(
    world: World, played_mlflow: MlflowStandIn
) -> None:
    egress = registry.get(Security).egress
    world.send_to(Kind.MLFLOW, played_mlflow.address, key=KEY)
    [rule] = egress.rules()
    assert rule.host == "127.0.0.1"
    assert rule.internal
    world.sender.targets.delete_project(CLAIMS_PROJECT_ID)
    assert egress.rules() == []
    assert registry.get(Security).secrets.list() == []
    assert world.sender.targets.get(CLAIMS_PROJECT_ID) is None
    actions = [it.action for it in registry.get(Security).audit.search(AuditFilter()).entries]
    assert {"api.run_target_saved", "api.run_target_removed"} <= set(actions)


# --- corner cases --------------------------------------------------------------------------------------


def test_names_that_mlflow_refuses_are_changed_by_a_rule() -> None:
    assert (
        mlflow.clean_name("test/Water: damage (A&B)/passed_rate")
        == "test/Water_ damage _A_B_/passed_rate"
    )
    assert mlflow.clean_name("/../a//b/./c ") == "a/b/c"
    assert mlflow.clean_name("Prüfung/Öl") == "Prüfung/Öl"
    assert mlflow.clean_name("/") == "_"
    assert len(mlflow.clean_name("x" * 300)) == 250
    assert wandb.clean_name("test/Water: damage/passed_rate") == "test/Water__damage/passed_rate"
    assert wandb.clean_name("2024/a") == "_2024/a"
    names = own_names(["a:b", "a;b", "a_b"], mlflow.clean_name)
    assert names == {"a:b": "a_b", "a;b": "a_b_2", "a_b": "a_b_3"}, "two names never become one"


def test_a_value_that_the_tool_refuses_is_noted_and_the_rest_arrives(world: World) -> None:
    """A server of long ago takes only short values."""
    with MlflowStandIn(longest_value=250).running() as tool:
        assert isinstance(tool, MlflowStandIn)
        modules = tuple(f"model.layers.{number}.self_attn.q_proj" for number in range(40))
        spec = sample_spec()
        spec = spec.model_copy(
            update={"adapter": spec.adapter.model_copy(update={"target_modules": modules})}
        )
        world.training.launch(spec, project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
        world.send_to(Kind.MLFLOW, tool.address)
        world.after(3600)
        [run] = tool.runs.values()
        assert run["params"]["adapter_target_modules"] == ", ".join(modules)[:249] + "…"
        assert run["params"]["stage_1_learning_rate"] == "0.0002"
        [copy] = world.sender.copies(CLAIMS_PROJECT_ID)
        assert copy.is_complete
        assert [note for note in copy.notes if "cut off after 250" in note]


def test_a_loss_that_is_not_a_number_is_left_out_with_a_note(
    world: World, mlflow_server: Mlflow
) -> None:
    world.training.scenario = Scenario.NOT_A_NUMBER
    run = world.launch()
    world.send_to(Kind.MLFLOW, mlflow_server.address)
    world.after(3600)
    shown = in_the_app(world, run, StepEvent, "loss")
    assert len(shown) == 30
    assert mlflow_server.points(run, "train/loss") == shown
    assert mlflow_server.data(run)[0]["status"] == "FAILED"
    [copy] = world.sender.copies(CLAIMS_PROJECT_ID)
    assert any("“train/loss” was not a number at step 31" in note for note in copy.notes)


def test_a_pause_makes_no_second_run(world: World, mlflow_server: Mlflow) -> None:
    run = world.launch()
    world.send_to(Kind.MLFLOW, mlflow_server.address)
    world.after(120)
    world.training.pause(run.id)
    world.after(3600)
    _, _, tags = mlflow_server.data(run)
    assert tags["nx.state"] == "paused"
    # The app is closed and opened again in the meantime.
    world.sender = Sender(world.clock.now)
    world.training.resume(run.id)
    world.after(3600)
    assert len(mlflow_server.runs(run)) == 1
    assert mlflow_server.points(run, "train/loss") == in_the_app(world, run, StepEvent, "loss")
    info, _, tags = mlflow_server.data(run)
    assert (info["status"], tags["nx.state"]) == ("FINISHED", "succeeded")


def test_a_pause_in_weights_and_biases(world: World, wandb_server: WandbStandIn) -> None:
    run = world.launch()
    world.send_to(Kind.WANDB, wandb_server.address)
    world.after(120)
    world.training.pause(run.id)
    world.after(10)
    assert wandb_server.runs[run.id]["state"] == "preempting"
    world.training.resume(run.id)
    world.after(3600)
    assert len(wandb_server.runs) == 1
    assert wandb_server.runs[run.id]["state"] == "finished"
    lines = wandb_server.runs[run.id]["files"]["wandb-history.jsonl"]
    assert [(it["step"], it["train/loss"]) for it in lines] == in_the_app(
        world, run, StepEvent, "loss"
    )


def test_numbers_wait_for_the_checkpoint_that_makes_them_final() -> None:
    events = sample_events()
    steps = [number for number, event in enumerate(events) if isinstance(event, StepEvent)]
    before_first_check = events[: steps[3]]
    assert not ready(before_first_check, all_of_them=False)
    assert ready(before_first_check, all_of_them=True) == before_first_check
    some = ready(events[: steps[40]], all_of_them=False)
    assert some[-1].type == "checkpoint"
    assert ready(events, all_of_them=False) == events


def test_steps_that_were_trained_twice_are_in_the_note(
    world: World, played_mlflow: MlflowStandIn
) -> None:
    """A run crashes, its last steps arrive because it has ended, and then somebody resumes it."""
    run = world.launch()
    events = world.training._events[run.id]
    crash = next(n for n, it in enumerate(events) if isinstance(it, StepEvent) and it.step == 40)
    first, again = events[: crash + 1], []
    for event in events[crash - 8 :]:
        later = {"seq": event.seq + 100, "elapsed_s": event.elapsed_s + 100}
        again.append(event.model_copy(update=later))
    world.training._events[run.id] = first
    world.send_to(Kind.MLFLOW, played_mlflow.address)
    world.after(3600)
    [there] = played_mlflow.runs.values()
    assert there["status"] == "FAILED"
    world.training._events[run.id] = [*first, *again]
    world.training._change(run.id, state=RunState.RUNNING, ended_at=None)
    world.after(3600)
    assert len(played_mlflow.runs) == 1
    assert there["status"] == "FINISHED"
    [copy] = world.sender.copies(CLAIMS_PROJECT_ID)
    [note] = [note for note in copy.notes if note.startswith("Some steps were trained twice")]
    assert "the tool has both" in note


def test_an_answer_that_gets_lost_makes_nothing_double(
    world: World, played_mlflow: MlflowStandIn, wandb_server: WandbStandIn
) -> None:
    run = world.launch()
    world.send_to(Kind.MLFLOW, played_mlflow.address)
    for seconds in (1, 40, 70, 3600):  # one after another, so that each call loses its answer once
        played_mlflow.lose_answers = 1
        world.after(seconds)
        world.after(7200)
    assert len(played_mlflow.runs) == 1
    [there] = played_mlflow.runs.values()
    points = sorted((step, value) for step, _, value in there["metrics"]["train/loss"])
    assert points == in_the_app(world, run, StepEvent, "loss")

    world.send_to(Kind.WANDB, wandb_server.address)
    for lost in (1, 3, 4):
        wandb_server.lose_answers = lost
        world.sender._looked_at.clear()
        world.after(1)
        world.after(7200)
    lines = wandb_server.runs[run.id]["files"]["wandb-history.jsonl"]
    assert [(it["step"], it["train/loss"]) for it in lines] == in_the_app(
        world, run, StepEvent, "loss"
    )


def test_the_tool_is_away_and_everything_follows_later(world: World, mlflow_server: Mlflow) -> None:
    played = mlflow_server.played
    if played is None:
        pytest.skip("the test cannot switch the real one off")
    run = world.launch()
    world.send_to(Kind.MLFLOW, mlflow_server.address)
    world.after(60)
    played.down = True
    waits: list[int] = []
    tries = 0
    for _ in range(8):
        world.after(3600)
        problem = world.target.problem
        assert problem
        assert problem.trouble is Trouble.NO_ANSWER
        assert problem.next_try_at
        waits.append(round((problem.next_try_at - world.clock.now()).total_seconds()))
        tries = problem.tries
    assert waits == [30, 60, 120, 300, 600, 1800, 1800, 1800]
    world.after(5)
    assert world.target.problem
    assert world.target.problem.tries == tries, "it waits for its turn"
    assert world.training.get_run(run.id).state is RunState.SUCCEEDED, "training did not wait"
    played.down = False
    world.after(3600)
    assert world.target.problem is None
    assert mlflow_server.points(run, "train/loss") == in_the_app(world, run, StepEvent, "loss")


@pytest.mark.parametrize("user_name", [None, "dana"])
def test_the_key_has_ended_and_the_run_goes_on(
    world: World, played_mlflow: MlflowStandIn, user_name: str | None
) -> None:
    run = world.launch()
    good = basic(user_name, KEY) if user_name else bearer(KEY)
    played_mlflow.authorization = good
    world.send_to(Kind.MLFLOW, played_mlflow.address, key=KEY, user_name=user_name)
    world.after(60)
    assert world.target.problem is None
    played_mlflow.authorization = "another one"
    world.after(60)
    world.after(3600)
    problem = world.target.problem
    assert problem
    assert problem.trouble is Trouble.KEY
    assert "does not take the key" in problem.detail
    assert KEY not in repr(world.target)
    assert world.training.get_run(run.id).state is RunState.SUCCEEDED
    logged = [
        entry.event.summary
        for entry in getattr(registry.get(Projects), "entries", [])
        if entry.line_id == CLAIMS_LINE_ID
    ]
    assert logged.count("The copies of runs do not reach MLflow. Training goes on.") <= 1
    # The user enters a new key, and nothing is missing.
    played_mlflow.authorization = good
    world.send_to(Kind.MLFLOW, played_mlflow.address, key=KEY, user_name=user_name)
    world.after(1)
    assert world.target.problem is None
    [there] = played_mlflow.runs.values()
    assert len(there["metrics"]["train/loss"]) == 60


def test_a_tool_outside_the_company_is_confirmed_once(world: World) -> None:
    security = FakeSecurity()
    security.egress.names = {
        "api.wandb.ai": ["8.8.8.8"],
        "mlflow.corp.example": ["10.0.0.5"],
    }
    registry.current().provide(Security, security)
    with pytest.raises(OutsideNotConfirmedError, match=r"api\.wandb\.ai is outside"):
        world.send_to(Kind.WANDB, "https://api.wandb.ai")
    assert security.egress.rules() == [], "a refused address does not stay open"
    assert world.sender.targets.get(CLAIMS_PROJECT_ID) is None

    saved = world.send_to(Kind.WANDB, "https://api.wandb.ai", outside_confirmed=True)
    assert saved.outside_confirmed_at
    [rule] = security.egress.rules()
    assert not rule.internal
    again = world.send_to(
        Kind.WANDB,
        "https://api.wandb.ai",
        allow_address=False,
        key=None,
        sends=RunCopyParts(links=False),
    )
    assert again.outside_confirmed_at == saved.outside_confirmed_at, "not asked twice"

    # A tool inside needs no such question, until its name leads outside one day.
    inside = world.send_to(Kind.MLFLOW, "https://mlflow.corp.example", key=KEY)
    assert inside.outside_confirmed_at is None
    security.egress.names["mlflow.corp.example"] = ["8.8.8.8"]
    world.launch()
    world.after(60)
    problem = world.target.problem
    assert problem
    assert problem.trouble is Trouble.ADDRESS
    assert "leads outside your network" in problem.detail
    assert all(it.host != "mlflow.corp.example" for it in security.egress.connections)


def test_a_run_that_somebody_deleted_there_does_not_come_back(
    world: World, mlflow_server: Mlflow
) -> None:
    run = world.launch()
    other = world.launch()
    world.send_to(Kind.MLFLOW, mlflow_server.address)
    world.after(60)
    [there] = mlflow_server.runs(run)
    mlflow_server.ask("runs/delete", run_id=there)
    world.after(3600)
    assert mlflow_server.runs(run) == []
    copies = {copy.run_id: copy for copy in world.sender.copies(CLAIMS_PROJECT_ID)}
    assert copies[run.id].is_gone
    assert copies[other.id].is_complete
    assert world.target.problem is None


def test_an_address_that_is_not_the_tool(world: World) -> None:
    class LoginPage(RunTool):
        def answer(self, path: str, query: Any, body: Any) -> Any:
            return 200, {"title": "Please sign in"}

    world.launch()
    for kind in (Kind.MLFLOW, Kind.WANDB):
        with LoginPage().running() as page:
            world.send_to(kind, page.address)
            problem = world.sender.check(CLAIMS_PROJECT_ID).problem
            assert problem
            assert problem.trouble is Trouble.NOT_THE_TOOL


def test_a_place_that_weights_and_biases_does_not_know(
    world: World, wandb_server: WandbStandIn
) -> None:
    world.launch()
    world.send_to(Kind.WANDB, wandb_server.address, place="other-team/claims")
    world.after(1)
    problem = world.target.problem
    assert problem
    assert problem.trouble is Trouble.PLACE
    assert "entity other-team not found" in problem.detail


def test_a_silent_run_is_not_called_crashed(world: World, wandb_server: WandbStandIn) -> None:
    run = world.launch()
    world.send_to(Kind.WANDB, wandb_server.address)
    world.after(1)
    before = wandb_server.runs[run.id]["streams"]
    world.after(1)
    assert wandb_server.runs[run.id]["streams"] == before
    world.training._since[run.id] = world.clock.seconds + 500  # nothing new for a while
    world.after(70)
    assert wandb_server.runs[run.id]["streams"] == before + 1


def test_the_key_is_not_sent_to_another_computer(
    world: World, played_mlflow: MlflowStandIn
) -> None:
    world.send_to(Kind.MLFLOW, played_mlflow.address, key=KEY)
    with pytest.raises(TargetInvalidError, match="another computer"):
        world.send_to(Kind.MLFLOW, "http://127.0.0.1:9", key=None)


@pytest.mark.parametrize(
    ("entered", "address"),
    [
        ("http://localhost:5000/#/experiments/1", "http://localhost:5000"),
        ("MLflow.Corp.example/tracking/", "https://mlflow.corp.example/tracking"),
        ("https://api.wandb.ai/", "https://api.wandb.ai"),
    ],
)
def test_an_address_as_people_copy_it(entered: str, address: str) -> None:
    assert clean_address(entered) == address


@pytest.mark.parametrize(
    "entered", ["", "ftp://x", "http://", "http://dana:secret@host", "http://x:99999"]
)
def test_an_address_that_makes_no_sense(entered: str) -> None:
    with pytest.raises(TargetInvalidError) as caught:
        clean_address(entered)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("place", ["", "a/b/c", "/claims", "team/", "team/a:b", "x" * 129])
def test_a_project_name_that_makes_no_sense(place: str) -> None:
    with pytest.raises(TargetInvalidError):
        clean_place(Kind.WANDB, place)


def test_the_routes(client: Any, played_mlflow: MlflowStandIn) -> None:
    service().sender.close()
    base = f"/api/v1/api/projects/{CLAIMS_PROJECT_ID}"
    assert client.get(f"{base}/run-target").json() is None
    assert client.post(f"{base}/run-target/try").json()["code"] == "api.run_target_not_found"
    body = {"tool": "mlflow", "address": played_mlflow.address, "place": "Claims", "key": KEY}
    refused = client.put(f"{base}/run-target", json=body)
    assert (refused.status_code, refused.json()["code"]) == (409, "api.address_not_allowed")
    saved = client.put(f"{base}/run-target", json=body | {"allow_address": True})
    assert saved.status_code == 200, saved.text
    assert KEY not in saved.text
    assert saved.json()["has_key"]
    assert client.post(f"{base}/run-target/try").json()["problem"] is None
    assert not client.post(f"{base}/run-target/switch", json={"on": False}).json()["is_on"]
    assert client.get(f"{base}/run-copies").json() == []
    assert client.delete(f"{base}/run-target").status_code == 204
    assert client.get(f"{base}/run-target").json() is None

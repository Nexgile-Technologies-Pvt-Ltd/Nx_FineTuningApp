"""The guide for a new model line, and the practice project. Every state is made up."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.contracts.compute import Compute, Target, TargetKind
from nx_engine.contracts.fit import Fit, FitVerdict, RunKind, StartDecision, Verdict
from nx_engine.contracts.projects import Projects, Stage, StageState, StageStatus
from nx_engine.contracts.security import Audit
from nx_engine.core import db, registry
from nx_engine.core.db import Database
from nx_engine.core.settings import Settings
from nx_engine.fakes.compute import FakeCompute, laptop, workstation
from nx_engine.fakes.fit import FakeFit
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.projects import pipeline
from nx_engine.modules.projects.models import GuideRow
from nx_engine.modules.projects.service import ProjectsService

from .support import Keeper, a_line, a_project

API = "/api/v1/projects"
DAY = datetime(2026, 12, 1, 12, tzinfo=UTC)
A_VERDICT = FakeFit().latest_verdict("any line")
assert A_VERDICT is not None


class Fits(FakeFit):
    """The fit check, with the answer that a test wants."""

    def __init__(self) -> None:
        self.answer: Verdict | None = None
        self.missing: tuple[str, ...] = ()
        self.changed_since: tuple[str, ...] = ()
        self.is_overruled = False

    def latest_verdict(self, line_id: str) -> FitVerdict | None:
        if self.answer is None or A_VERDICT is None:
            return None
        return replace(
            A_VERDICT,
            verdict=self.answer,
            headline=f"Sample: the answer is “{self.answer}”.",
            decided_at=DAY,
            missing=self.missing,
            changed_since=self.changed_since,
        )

    def may_start(self, line_id: str, kind: RunKind) -> StartDecision:
        verdict = self.latest_verdict(line_id)
        if verdict is None:
            return StartDecision(allowed=False, code="no_verdict", reason="Sample: not checked.")
        if self.is_overruled:
            return StartDecision(
                allowed=True, code="overruled", reason="Sample: overruled.", override_id="sample"
            )
        return StartDecision(
            allowed=not verdict.is_no,
            code="verdict_is_no" if verdict.is_no else "fits",
            reason=verdict.headline,
            next_step="Sample: do this instead." if verdict.is_no else "",
        )


class Computes(FakeCompute):
    def __init__(self) -> None:
        super().__init__(machine=workstation())
        self.servers: Sequence[Target] = ()

    def targets(self) -> list[Target]:
        here = Target(id="local", kind=TargetKind.LOCAL, name="This computer", is_reachable=True)
        return [here, *self.servers]


class World:
    """One new line, and the modules around it."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        projects = registry.get(Projects)
        assert isinstance(projects, ProjectsService)
        self.projects = projects
        self.audit = FakeAudit()
        self.fit = Fits()
        self.compute = Computes()
        registry.current().provide(Audit, self.audit)
        registry.current().provide(Fit, self.fit)
        registry.current().provide(Compute, self.compute)
        # One stand-in answers for every stage. A test takes away what it wants to be silent.
        projects._participants.clear()
        self.part = Keeper("sample part", tuple(Stage))
        projects.register(self.part)
        self.project_id = projects.create_project(a_project()).id
        self.line_id = projects.create_line(self.project_id, a_line()).id
        for stage in Stage:
            self.say(stage, StageState.NOT_STARTED)

    def say(self, stage: Stage, state: StageState, day: int | None = None) -> None:
        self.part.states[self.line_id, stage] = StageStatus(
            stage=stage,
            state=state,
            reason=f"{stage} is {state}.",
            screen_path=f"/{stage}",
            changed_at=None if day is None else DAY + timedelta(days=day),
        )

    def done(self, *stages: Stage) -> None:
        for stage in stages:
            self.say(stage, StageState.DONE, list(Stage).index(stage))

    def guide(self, line_id: str | None = None) -> dict[str, Any]:
        answer = self.client.get(f"{API}/lines/{line_id or self.line_id}/guide")
        assert answer.status_code == 200, answer.text
        guide: dict[str, Any] = answer.json()
        return guide

    def step(self, name: str) -> dict[str, Any]:
        steps: list[dict[str, Any]] = self.guide()["steps"]
        return next(one for one in steps if one["id"] == name)

    def change(self, **body: Any) -> dict[str, Any]:
        answer = self.client.put(f"{API}/lines/{self.line_id}/guide", json=body)
        assert answer.status_code == 200, answer.text
        guide: dict[str, Any] = answer.json()
        return guide


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """`training` is off here, also when the app has it."""
    return replace(settings, disable_modules=settings.disable_modules | {"training", "distill"})


@pytest.fixture
def world(workspace: Database, client: TestClient) -> Iterator[World]:
    computer = registry.get(Compute)
    yield World(client)
    registry.current().provide(Compute, computer)  # the workspace stops the real one


def states(guide: dict[str, Any]) -> dict[str, str]:
    return {one["id"]: one["state"] for one in guide["steps"]}


# --- Which step comes next -------------------------------------------------------------------------


def test_a_new_line_begins_with_the_fit_check(world: World) -> None:
    guide = world.guide()
    assert [one["number"] for one in guide["steps"]] == list(range(1, 11))
    assert guide["steps"][0]["state"] == "done"  # the task is described, because the line is there
    assert (guide["current"], guide["stop"]) == ("fit", None)
    assert guide["starts_from"] == "documents"
    assert (guide["started_at"], guide["is_open"]) == (None, False)


def test_the_way_from_the_first_to_the_last_step(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    for stage in Stage:
        assert world.guide()["current"] == stage.value
        world.done(stage)
    guide = world.guide()
    assert guide["current"] is None
    assert set(states(guide).values()) == {"done"}


@pytest.mark.parametrize(
    "answer",
    [
        Verdict.IMPROVE_PROMPT,
        Verdict.USE_RETRIEVAL,
        Verdict.USE_SMALLER_MODEL,
        Verdict.NO_PAYBACK,
    ],
)
def test_the_guide_stops_when_the_answer_is_no(world: World, answer: Verdict) -> None:
    world.fit.answer = answer
    guide = world.guide()
    assert (guide["current"], guide["stop"]) == ("fit", "do_not_fine_tune")
    fit = world.step("fit")
    assert fit["reason"] == f"Sample: the answer is “{answer}”."
    assert fit["next_step"] == "Sample: do this instead."
    later = world.step("connect")
    assert (later["state"], later["reason"]) == ("later", "The guide has stopped at “Fit check”.")


def test_what_is_done_stays_done_when_the_guide_stops(world: World) -> None:
    world.done(Stage.CONNECT)
    world.fit.answer = Verdict.NO_PAYBACK
    assert states(world.guide())["connect"] == "done"


def test_the_guide_goes_on_when_somebody_has_overruled_the_no(world: World) -> None:
    world.fit.answer = Verdict.NO_PAYBACK
    world.fit.is_overruled = True
    guide = world.guide()
    assert (guide["current"], guide["stop"]) == ("connect", None)


def test_not_yet_lets_the_work_on_the_examples_go_on_and_then_asks_again(world: World) -> None:
    world.fit.answer = Verdict.NOT_YET
    world.fit.missing = ("Add at least 100 more examples.",)
    guide = world.guide()
    assert (guide["current"], guide["stop"]) == ("connect", None)
    assert world.step("fit")["missing"] == ["Add at least 100 more examples."]

    world.done(Stage.CONNECT, Stage.CURATE, Stage.BUILD_DATASET)
    assert world.guide()["current"] == "fit"
    world.fit.answer = Verdict.FINE_TUNE
    assert world.guide()["current"] == "train"


def test_a_no_after_the_training_does_not_stop_the_guide(world: World) -> None:
    """The model is there. Whether it still pays is another question."""
    world.done(Stage.CONNECT, Stage.CURATE, Stage.BUILD_DATASET, Stage.TRAIN)
    world.fit.answer = Verdict.USE_SMALLER_MODEL
    guide = world.guide()
    assert (guide["current"], guide["stop"]) == ("evaluate", None)
    assert states(guide)["fit"] == "needs_attention"


# --- The computer cannot train ---------------------------------------------------------------------


def test_without_a_gpu_the_guide_stops_before_the_training(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    world.compute.machine = laptop()
    guide = world.guide()
    # Said at once, but it stops only where it matters. The data can be prepared.
    assert (guide["current"], guide["stop"]) == ("connect", None)
    assert guide["cannot_train_because"].startswith("This computer cannot train a model.")

    world.done(Stage.CONNECT, Stage.CURATE, Stage.BUILD_DATASET)
    guide = world.guide()
    assert (guide["current"], guide["stop"]) == ("train", "cannot_train")
    train = world.step("train")
    assert "GPU server" in train["next_step"]
    assert states(guide)["evaluate"] == "later"


def test_the_reason_is_the_one_of_the_computer(world: World) -> None:
    gpu = replace(workstation().gpus[0], can_train=False, problem="Sample: the driver is too old.")
    world.compute.machine = replace(workstation(), gpus=(gpu,))
    assert world.guide()["cannot_train_because"].endswith("Sample: the driver is too old.")


def test_a_gpu_server_is_enough(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    world.compute.machine = laptop()
    world.done(Stage.CONNECT, Stage.CURATE, Stage.BUILD_DATASET)
    server = Target(id="server", kind=TargetKind.SSH, name="Sample server")
    world.compute.servers = (server,)
    guide = world.guide()
    assert (guide["current"], guide["stop"], guide["cannot_train_because"]) == ("train", None, None)

    world.compute.servers = (replace(server, is_reachable=False, problem="Sample: no answer."),)
    guide = world.guide()
    assert guide["stop"] == "cannot_train"
    assert "“Sample server” does not answer. Sample: no answer." in guide["cannot_train_because"]


def test_a_check_of_the_computer_that_breaks_stops_nobody(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def breaks(**_: object) -> None:
        raise RuntimeError("sample")

    monkeypatch.setattr(world.compute, "probe", breaks)
    world.fit.answer = Verdict.FINE_TUNE
    world.done(Stage.CONNECT, Stage.CURATE, Stage.BUILD_DATASET)
    guide = world.guide()
    assert (guide["current"], guide["stop"]) == ("train", None)


# --- An earlier choice changes ---------------------------------------------------------------------


def test_a_change_of_an_earlier_step_shows_what_to_do_again(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    world.done(*Stage)
    world.say(Stage.BUILD_DATASET, StageState.DONE, 20)  # a new version of the dataset
    guide = world.guide()
    assert guide["current"] == "train"
    again = [name for name, state in states(guide).items() if state == "do_again"]
    assert again == ["train", "evaluate", "approve", "serve", "monitor"]
    assert world.step("train")["reason"] == "“Build dataset” has changed since this was done."


def test_an_answer_of_the_fit_check_that_is_out_of_date_is_asked_again(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    world.fit.changed_since = ("Sample: a price has changed.",)
    fit = world.step("fit")
    assert fit["state"] == "do_again"
    assert "Sample: a price has changed." in fit["reason"]
    # Each new example changes the facts. So it is asked once, when the data is ready.
    assert world.guide()["current"] == "connect"
    world.done(Stage.CONNECT, Stage.CURATE, Stage.BUILD_DATASET)
    assert world.guide()["current"] == "fit"
    world.fit.is_overruled = True
    assert world.guide()["current"] == "train"


# --- The user has a dataset already ----------------------------------------------------------------


def test_someone_with_examples_skips_the_documents(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    guide = world.change(is_open=True, starts_from="examples")
    assert guide["current"] == "build_dataset"
    assert [states(guide)[name] for name in ("connect", "curate")] == ["not_needed"] * 2
    # And back again: the steps with the documents are there again.
    assert world.change(is_open=True, starts_from="documents")["current"] == "connect"


def test_a_line_that_has_a_dataset_starts_after_it(world: World) -> None:
    world.done(Stage.BUILD_DATASET)
    guide = world.guide()
    assert (guide["starts_from"], guide["current"]) == ("examples", "fit")
    world.fit.answer = Verdict.FINE_TUNE
    assert world.guide()["current"] == "train"


def test_documents_that_are_there_are_never_called_needless(world: World) -> None:
    world.say(Stage.CONNECT, StageState.FAILED)
    guide = world.change(is_open=True, starts_from="examples")
    assert [states(guide)[name] for name in ("connect", "curate")] == ["failed", "not_needed"]


# --- Leave and continue ----------------------------------------------------------------------------


def test_the_guide_can_be_left_and_continued_at_every_step(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    started = world.change(is_open=True, starts_from="examples")["started_at"]
    assert started is not None
    for stage in list(Stage)[2:]:
        before = world.guide()
        left = world.change(is_open=False)
        assert open_guide(world) is None
        assert (left["current"], states(left)) == (stage.value, states(before))
        again = world.change(is_open=True)
        assert again == before
        assert open_guide(world) == before
        world.done(stage)
    assert world.guide()["current"] is None


def open_guide(world: World, project_id: str | None = None) -> dict[str, Any] | None:
    answer = world.client.get(f"{API}/{project_id or world.project_id}/guide")
    assert answer.status_code == 200, answer.text
    guide: dict[str, Any] | None = answer.json()["guide"]
    return guide


def test_only_one_guide_stands_above_the_screens_of_a_project(world: World) -> None:
    first = world.line_id
    world.change(is_open=True)
    other = world.projects.create_project(a_project("Sample: other")).id
    elsewhere = world.projects.create_line(other, a_line()).id
    world.client.put(f"{API}/lines/{elsewhere}/guide", json={"is_open": True})
    second = world.projects.create_line(world.project_id, a_line("Sample: second")).id
    world.client.put(f"{API}/lines/{second}/guide", json={"is_open": True})
    for project_id, line_id in ((world.project_id, second), (other, elsewhere)):
        shown = open_guide(world, project_id)
        assert shown is not None
        assert shown["line_id"] == line_id
    assert world.guide(first)["is_open"] is False


def test_an_archived_line_shows_no_guide_and_takes_no_change(world: World) -> None:
    world.change(is_open=True)
    world.projects.archive_line(world.line_id)
    assert open_guide(world) is None
    answer = world.client.put(f"{API}/lines/{world.line_id}/guide", json={"is_open": True})
    assert answer.json()["code"] == "projects.line_archived"
    world.projects.delete_line(world.line_id, confirm_name=a_line().name)
    with db.read_session() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(GuideRow)) == 0


# --- Steps that the app cannot see -----------------------------------------------------------------


def say(world: World, step: str, is_done: bool = True) -> dict[str, Any]:
    answer = world.client.put(
        f"{API}/lines/{world.line_id}/guide/steps/{step}", json={"is_done": is_done}
    )
    found: dict[str, Any] = answer.json()
    return found


def test_the_user_says_what_no_module_answers_for(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    world.part._stages = tuple(one for one in Stage if one is not Stage.CONNECT)
    connect = world.step("connect")
    assert (connect["state"], connect["asks_user"], connect["can_skip"]) == ("to_do", True, False)

    guide = say(world, "connect")
    assert (guide["current"], states(guide)["connect"]) == ("curate", "done")
    guide = say(world, "connect", is_done=False)
    assert (guide["current"], states(guide)["connect"]) == ("connect", "to_do")

    # From now on the module answers. What the user said before does not count any more.
    say(world, "connect")
    world.part._stages = tuple(Stage)
    assert world.guide()["current"] == "connect"


def test_a_step_that_a_module_answers_for_cannot_be_said(world: World) -> None:
    for step in ("train", "fit", "task"):
        assert say(world, step)["code"] == "projects.guide_step_is_seen"


def test_a_step_that_this_version_does_not_have_can_be_skipped(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    world.done(Stage.CONNECT)
    world.part._stages = tuple(one for one in Stage if one is not Stage.TRAIN)
    train = world.step("train")
    assert (train["state"], train["asks_user"], train["can_skip"]) == ("not_here", True, True)
    guide = say(world, "train")
    assert states(guide)["train"] == "not_needed"


def test_an_earlier_change_makes_a_said_step_out_of_date(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(pipeline.OWNERS, Stage.MONITOR, "projects")  # a module that is there
    world.fit.answer = Verdict.FINE_TUNE
    world.part._stages = tuple(one for one in Stage if one is not Stage.MONITOR)
    say(world, "monitor")
    assert world.step("monitor")["state"] == "done"
    world.say(Stage.TRAIN, StageState.DONE, 365 * 100)  # trained again later
    assert world.step("monitor")["state"] == "do_again"


# --- The practice project --------------------------------------------------------------------------


def practise(world: World) -> dict[str, str]:
    answer = world.client.post(f"{API}/sample")
    assert answer.status_code == 200, answer.text
    place: dict[str, str] = answer.json()
    return place


def test_the_practice_project_is_marked_and_made_only_once(world: World) -> None:
    place = practise(world)
    assert practise(world) == place
    project = world.client.get(f"{API}/{place['project_id']}").json()
    assert project["is_sample"] is True
    assert world.client.get(f"{API}/{world.project_id}").json()["is_sample"] is False
    guide = world.guide(place["line_id"])
    assert (guide["is_sample"], guide["starts_from"]) == (True, "examples")


def test_the_mark_stays_when_the_practice_project_gets_another_name(world: World) -> None:
    place = practise(world)
    body = {"name": "Our claims", "business_unit": "Sales", "owner_name": "Somebody"}
    changed = world.client.put(f"{API}/{place['project_id']}", json=body).json()
    assert (changed["name"], changed["is_sample"]) == ("Our claims", True)
    assert practise(world) == place


def test_an_archived_practice_project_comes_back(world: World) -> None:
    place = practise(world)
    world.projects.archive_line(place["line_id"])
    world.projects.archive_project(place["project_id"])
    assert practise(world) == place
    assert world.projects.require_writable(place["line_id"])


def test_practice_can_start_from_nothing_again(world: World) -> None:
    place = practise(world)
    name = world.projects.get(place["project_id"]).name
    world.projects.delete_project(place["project_id"], confirm_name=name)
    again = practise(world)
    assert again["project_id"] != place["project_id"]


def test_the_practice_files_say_that_they_are_made_up(world: World) -> None:
    url = f"{API}/lines/{practise(world)['line_id']}/guide/files"
    examples = world.client.get(f"{url}/examples")
    assert "sample-claims.jsonl" in examples.headers["content-disposition"]
    rows = [json.loads(line)["messages"] for line in examples.text.splitlines()]
    questions = {row[0]["content"] for row in rows}
    assert len(questions) == len(rows) >= 100  # the fit check asks for at least 100
    cases = list(csv.DictReader(io.StringIO(world.client.get(f"{url}/cases").text)))
    assert {case["category"] for case in cases} == {"travel", "meals", "equipment"}
    assert all(text.startswith("SAMPLE ") for text in questions | {c["question"] for c in cases})
    assert questions.isdisjoint({case["question"] for case in cases})  # nothing is learnt by heart


def test_practice_ends_well_without_a_release(world: World) -> None:
    """A practice version cannot pass every rule: nobody pays for a model to compare it with."""
    world.line_id = practise(world)["line_id"]
    world.fit.is_overruled, world.fit.answer = True, Verdict.NOT_YET
    for stage in Stage:
        world.say(stage, StageState.NOT_STARTED)
    assert not any(one["can_skip"] for one in world.guide()["steps"])

    world.done(Stage.BUILD_DATASET, Stage.TRAIN)
    # The test itself is a part of the practice.
    assert world.step("evaluate")["can_skip"] is False
    assert say(world, "evaluate")["code"] == "projects.guide_step_is_seen"
    world.say(Stage.EVALUATE, StageState.NEEDS_ATTENTION, 7)
    assert world.step("evaluate")["reason"] == "evaluate is needs_attention."

    for step, after in (
        ("evaluate", "approve"), ("approve", "serve"), ("serve", "monitor"), ("monitor", None),
    ):  # fmt: skip
        guide = say(world, step)
        assert (states(guide)[step], guide["current"]) == ("not_needed", after)
    assert "for real questions" in world.step("serve")["reason"]

    assert say(world, "evaluate", is_done=False)["current"] == "evaluate"
    say(world, "evaluate")
    world.say(Stage.EVALUATE, StageState.RUNNING, 8)  # one more test
    assert world.guide()["current"] == "evaluate"
    world.say(Stage.EVALUATE, StageState.DONE, 9)
    evaluate = world.step("evaluate")
    assert (evaluate["state"], evaluate["can_skip"]) == ("done", False)


def test_real_work_cannot_skip_the_test_or_the_release(world: World) -> None:
    world.fit.answer = Verdict.FINE_TUNE
    world.done(Stage.CONNECT, Stage.CURATE, Stage.BUILD_DATASET, Stage.TRAIN)
    world.say(Stage.EVALUATE, StageState.NEEDS_ATTENTION, 7)
    assert not any(one["can_skip"] for one in world.guide()["steps"])
    for step in ("evaluate", "approve", "serve", "monitor"):
        assert say(world, step)["code"] == "projects.guide_step_is_seen"


def test_a_line_with_real_work_gets_no_practice_file(world: World) -> None:
    answer = world.client.get(f"{API}/lines/{world.line_id}/guide/files/examples")
    assert (answer.status_code, answer.json()["code"]) == (404, "projects.sample_file_not_found")


# --- The activity log ------------------------------------------------------------------------------


def test_each_change_is_in_the_activity_log(world: World) -> None:
    world.part._stages = tuple(one for one in Stage if one is not Stage.CONNECT)
    world.change(is_open=True, starts_from="documents")
    say(world, "connect")
    place = practise(world)
    kinds = {(one.action, one.object_id) for one in world.audit.entries}
    assert ("projects.guide_changed", world.line_id) in kinds
    assert ("projects.guide_step_said", world.line_id) in kinds
    assert ("projects.project_created", place["project_id"]) in kinds

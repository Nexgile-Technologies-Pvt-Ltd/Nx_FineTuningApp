"""How far a line is, and its run log."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.contracts.projects import (
    ActiveRun,
    LineEvent,
    Outcome,
    Projects,
    Stage,
    StageState,
    StageStatus,
    Trigger,
    TriggerKind,
)
from nx_engine.core import db, events, registry
from nx_engine.core.db import Database
from nx_engine.core.ids import new_id
from nx_engine.core.settings import Settings
from nx_engine.modules.projects import run_log
from nx_engine.modules.projects.models import LogRow, RunRow, SessionRow
from nx_engine.modules.projects.service import LOGGED, ProjectsService

from .support import Keeper, a_line, a_project

URL = "/api/v1/projects/lines"
NOON = datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """`training` is off here, also when the app has it."""
    return replace(settings, disable_modules=settings.disable_modules | {"training", "distill"})


@pytest.fixture
def projects(workspace: Database) -> ProjectsService:
    service = registry.get(Projects)
    assert isinstance(service, ProjectsService)
    return service


@pytest.fixture
def line_id(projects: ProjectsService) -> str:
    return projects.create_line(projects.create_project(a_project()).id, a_line()).id


def part(projects: ProjectsService, module: str, *stages: Stage) -> Keeper:
    keeper = Keeper(module, stages)
    projects.register(keeper)
    return keeper


def say(part: Keeper, line_id: str, stage: Stage, state: StageState, **more: Any) -> None:
    values: dict[str, Any] = {"reason": f"{stage} is {state}."} | more
    part.states[line_id, stage] = StageStatus(stage=stage, state=state, **values)


def stages(client: TestClient, line_id: str) -> dict[str, dict[str, Any]]:
    answer = client.get(f"{URL}/{line_id}/pipeline")
    assert answer.status_code == 200, answer.text
    return {one["stage"]: one for one in answer.json()["stages"]}


def event(outcome: Outcome = Outcome.STARTED, **more: Any) -> LineEvent:
    values: dict[str, Any] = {
        "stage": Stage.TRAIN,
        "summary": f"Sample run {outcome}",
        "trigger": Trigger(kind=TriggerKind.USER, name="Sample Owner"),
        "outcome": outcome,
    }
    return LineEvent(**(values | more))


def rows(client: TestClient, line_id: str, **params: Any) -> list[dict[str, Any]]:
    answer = client.get(f"{URL}/{line_id}/runs", params=params)
    assert answer.status_code == 200, answer.text
    items: list[dict[str, Any]] = answer.json()["items"]
    return items


# --- Stages ----------------------------------------------------------------------------------------


def test_there_are_eight_stages_in_order(client: TestClient, line_id: str) -> None:
    answer = client.get(f"{URL}/{line_id}/pipeline").json()
    assert [one["number"] for one in answer["stages"]] == list(range(1, 9))
    assert [one["stage"] for one in answer["stages"]] == [stage.value for stage in Stage]
    assert answer["reached"] == "connect"


def test_a_module_that_is_off_is_not_available_and_not_failed(
    client: TestClient, line_id: str
) -> None:
    train = stages(client, line_id)["train"]
    assert (train["state"], train["screen_path"]) == ("not_available", None)
    assert train["reason"] == "The part “Training” is not in this version of the app yet."


def test_a_module_that_does_not_answer_yet_still_leads_to_its_screen(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    part(projects, "sources")  # in place of the real one, and without a stage
    connect = stages(client, line_id)["connect"]
    assert (connect["state"], connect["screen_path"]) == ("not_available", "/sources")
    assert connect["reason"] == "The part “Sources” does not say yet how far it is."


def test_a_state_is_asked_each_time_and_never_kept(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    training = part(projects, "training", Stage.TRAIN)
    for state in StageState:
        say(training, line_id, Stage.TRAIN, state, screen_path="/training", next_step="Go on.")
        train = stages(client, line_id)["train"]
        assert train["state"] == train["reported_state"] == state.value
        assert (train["reason"], train["next_step"]) == (f"train is {state}.", "Go on.")
        assert train["screen_path"] == "/training"


def test_two_runs_in_one_stage_are_both_there(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    training = part(projects, "training", Stage.TRAIN)
    distill = part(projects, "distill", Stage.TRAIN)
    say(training, line_id, Stage.TRAIN, StageState.DONE, active_runs=())
    running = [ActiveRun(run_id=name, name=name, started_at=NOON) for name in ("Try 1", "Try 2")]
    say(distill, line_id, Stage.TRAIN, StageState.RUNNING, active_runs=running)
    train = stages(client, line_id)["train"]
    assert train["state"] == "running"
    assert [run["name"] for run in train["active_runs"]] == ["Try 1", "Try 2"]


def test_a_later_stage_is_out_of_date_when_an_earlier_one_changed(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    data = part(projects, "datasets", Stage.BUILD_DATASET)
    training = part(projects, "training", Stage.TRAIN)
    tests = part(projects, "evaluation", Stage.EVALUATE)
    later = NOON + timedelta(hours=1)
    say(data, line_id, Stage.BUILD_DATASET, StageState.DONE, changed_at=NOON)
    say(training, line_id, Stage.TRAIN, StageState.DONE, changed_at=later)
    say(tests, line_id, Stage.EVALUATE, StageState.NEEDS_ATTENTION, changed_at=NOON)
    assert stages(client, line_id)["train"]["state"] == "done"

    say(
        data,
        line_id,
        Stage.BUILD_DATASET,
        StageState.DONE,
        changed_at=later + timedelta(seconds=1),
    )
    found = stages(client, line_id)
    assert found["build_dataset"]["state"] == "done"
    assert (found["train"]["state"], found["train"]["reported_state"]) == ("out_of_date", "done")
    assert found["train"]["reason"] == "“Build dataset” has changed since this was done."
    assert found["train"]["next_step"]
    # What needs a person says so, whatever is old.
    assert found["evaluate"]["state"] == "needs_attention"


def test_a_part_that_breaks_does_not_hide_the_others(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    part(projects, "training", Stage.TRAIN).breaks = True
    say(
        part(projects, "datasets", Stage.BUILD_DATASET),
        line_id,
        Stage.BUILD_DATASET,
        StageState.DONE,
    )
    found = stages(client, line_id)
    assert found["build_dataset"]["state"] == "done"
    assert found["train"]["state"] == "needs_attention"
    assert "“Training” could not say" in found["train"]["reason"]
    assert "made to fail" not in found["train"]["reason"]


# --- Run log ---------------------------------------------------------------------------------------


def test_a_run_is_one_row_from_start_to_end(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    projects.log(line_id, event(run_id="r1", job_id="j1", at=NOON))
    (row,) = rows(client, line_id)
    assert (row["outcome"], row["ended_at"], row["job_id"]) == ("started", None, "j1")
    end = event(
        Outcome.FAILED,
        run_id="r1",
        reason="Out of memory.",
        result_path="/training/runs/r1",
        at=NOON + timedelta(minutes=5),
    )
    projects.log(line_id, end)
    (row,) = rows(client, line_id)
    assert row["trigger"] == {"kind": "user", "name": "Sample Owner"}
    assert (row["outcome"], row["reason"]) == ("failed", "Out of memory.")
    assert (row["job_id"], row["result_path"]) == ("j1", "/training/runs/r1")
    assert row["started_at"] == "2026-12-01T12:00:00Z"
    assert row["ended_at"] == "2026-12-01T12:05:00Z"
    entries = client.get(f"{URL}/{line_id}/runs/{row['id']}/entries").json()
    assert [one["outcome"] for one in entries] == ["started", "failed"]


def test_an_end_that_arrives_before_its_start_stays_the_end(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    projects.log(line_id, event(Outcome.SUCCEEDED, run_id="r", at=NOON + timedelta(minutes=5)))
    projects.log(line_id, event(run_id="r", at=NOON))
    projects.log(line_id, event(Outcome.INFO, run_id="r", at=NOON + timedelta(minutes=6)))
    (row,) = rows(client, line_id)
    assert (row["outcome"], row["started_at"]) == ("succeeded", "2026-12-01T12:00:00Z")
    assert row["ended_at"] == "2026-12-01T12:05:00Z"


def test_the_same_run_id_in_two_lines_is_two_runs(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    other = projects.create_line(projects.get_line(line_id).project_id, a_line("Sample: Other")).id
    projects.log(line_id, event(run_id="r"))
    projects.log(other, event(Outcome.SUCCEEDED, run_id="r"))
    assert [row["outcome"] for row in rows(client, line_id)] == ["started"]
    (row,) = rows(client, other)
    assert client.get(f"{URL}/{line_id}/runs/{row['id']}/entries").json() == []


def test_the_log_is_filtered_by_stage_result_trigger_and_date(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    week = Trigger(kind=TriggerKind.SCHEDULE, name="Every Monday 02:00")
    projects.log(line_id, event(Outcome.FAILED, run_id="a", at=NOON))
    projects.log(
        line_id,
        event(Outcome.SUCCEEDED, stage=Stage.EVALUATE, trigger=week, at=NOON + timedelta(days=1)),
    )
    projects.log(line_id, event(Outcome.CANCELLED, run_id="b", at=NOON + timedelta(days=2)))

    def found(**params: Any) -> list[str]:
        return [row["outcome"] for row in rows(client, line_id, **params)]

    assert found() == ["cancelled", "succeeded", "failed"]
    assert found(stage="train") == ["cancelled", "failed"]
    assert found(outcome=["failed", "cancelled"]) == ["cancelled", "failed"]
    assert found(trigger="schedule") == ["succeeded"]
    day = (NOON + timedelta(days=1)).isoformat()
    assert found(since=day) == ["cancelled", "succeeded"]
    assert found(until=day) == ["failed"]
    assert client.get(f"{URL}/{line_id}/runs", params={"since": "2026-12-01"}).status_code == 422


def test_a_new_entry_is_told_to_the_screens(projects: ProjectsService, line_id: str) -> None:
    heard: list[dict[str, Any]] = []
    stop = events.subscribe(LOGGED, lambda group: heard.extend(one.data for one in group))
    projects.log(line_id, event(run_id="r"))
    until = time.monotonic() + 5
    while not heard and time.monotonic() < until:
        time.sleep(0.02)
    stop()
    assert [(one["line_id"], one["stage"], one["run_id"]) for one in heard] == [
        (line_id, "train", "r")
    ]


# --- While the app was closed ----------------------------------------------------------------------


def last_session(**values: Any) -> None:
    with db.session() as session:
        session.execute(sa.delete(SessionRow))
        session.add(SessionRow(id=new_id(), **values))


def test_the_log_shows_that_the_app_was_closed_and_what_came_after(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    projects.log(line_id, event(run_id="open", at=NOON))
    projects.log(line_id, event(Outcome.SUCCEEDED, run_id="ended", at=NOON))
    closed = NOON + timedelta(minutes=10)
    last_session(opened_at=NOON, closed_at=closed)
    run_log.app_opened()
    # The run ended while the app was closed, and its module says so now.
    end = NOON + timedelta(minutes=30)
    projects.log(line_id, event(Outcome.SUCCEEDED, run_id="open", at=end))

    ended, opened = rows(client, line_id)
    assert (opened["outcome"], opened["ended_at"]) == ("succeeded", "2026-12-01T12:30:00Z")
    entries = client.get(f"{URL}/{line_id}/runs/{opened['id']}/entries").json()
    gap = next(one for one in entries if one["closed_from"])
    assert gap["summary"] == run_log.GAP
    assert (gap["closed_from"], gap["closed_from_is_known"]) == ("2026-12-01T12:10:00Z", True)
    assert len(client.get(f"{URL}/{line_id}/runs/{ended['id']}/entries").json()) == 1


def test_after_a_crash_the_log_says_since_when_nothing_is_known(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    projects.log(line_id, event(run_id="r", at=NOON + timedelta(minutes=3)))
    last_session(opened_at=NOON, closed_at=None)
    run_log.app_opened()
    (row,) = rows(client, line_id)
    assert row["outcome"] == "started"  # its module has to say what became of it
    gap = client.get(f"{URL}/{line_id}/runs/{row['id']}/entries").json()[-1]
    assert gap["summary"] == run_log.CRASH
    assert (gap["closed_from"], gap["closed_from_is_known"]) == ("2026-12-01T12:03:00Z", False)


def test_closing_the_workspace_is_remembered(client: TestClient, workspace: Database) -> None:
    from nx_engine.modules.projects import service

    service.stop()
    with db.read_session() as session:
        assert session.scalars(sa.select(SessionRow)).one().closed_at is not None
    service.start()  # the workspace closes once more at the end of the test
    with db.read_session() as session:
        assert len(session.scalars(sa.select(SessionRow)).all()) == 2


# --- Size ------------------------------------------------------------------------------------------


def test_a_log_with_100_000_runs_opens_at_once(
    client: TestClient, projects: ProjectsService, line_id: str
) -> None:
    count = 100_000
    shared = {
        "line_id": line_id,
        "summary": "Sample",
        "trigger_kind": "user",
        "trigger_name": "Sample Owner",
    }
    with db.session() as session:
        session.execute(
            sa.insert(RunRow),
            [
                shared
                | {
                    "id": f"01900000-0000-7000-8000-{number:012d}",
                    "run_id": f"r{number}",
                    "stage": "train" if number % 2 else "evaluate",
                    "outcome": "failed" if number == 7 else "succeeded",
                    "started_at": NOON + timedelta(seconds=number),
                    "changed_at": NOON,
                }
                for number in range(count)
            ],
        )
        if session.get_bind().dialect.name == "postgresql":
            # The server does this by itself a minute after so many rows came. Before that it does
            # not know how many there are, and sorts all of them.
            session.execute(sa.text("ANALYZE projects_runs"))

    def timed(**params: Any) -> tuple[dict[str, Any], float]:
        # The best of a few, because other tests run at the same time on the same processor.
        best = float("inf")
        for _ in range(5):
            start = time.perf_counter()
            answer = client.get(f"{URL}/{line_id}/runs", params={"limit": 200} | params)
            best = min(best, time.perf_counter() - start)
        return answer.json(), best

    first, took = timed()
    assert took < 0.5
    assert first["items"][0]["started_at"] == "2026-12-02T15:46:39Z"
    second, took = timed(cursor=first["next_cursor"])
    assert took < 0.5
    assert second["items"][0]["id"] < first["items"][-1]["id"]
    # The one that failed is at the very end of the log.
    failed, took = timed(outcome="failed")
    assert took < 0.5
    assert len(failed["items"]) == 1
    _, took = timed(until=(NOON + timedelta(minutes=1)).isoformat())
    assert took < 0.5


def test_a_deleted_line_takes_its_log_along(projects: ProjectsService, line_id: str) -> None:
    projects.log(line_id, event(run_id="r"))
    projects.delete_line(line_id, confirm_name=projects.get_line(line_id).name)
    with db.read_session() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(RunRow)) == 0
        assert session.scalar(sa.select(sa.func.count()).select_from(LogRow)) == 0

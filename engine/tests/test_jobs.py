"""Slow work in processes of its own: `core.jobs`."""

import importlib
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import psutil
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.core import artifacts, clock, db, host, job_runner, jobs, process_tree
from nx_engine.core.api import create_app
from nx_engine.core.disks import DiskFullError
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.jobs import JobState
from nx_engine.core.models import JobRow
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest
from nx_engine.testing import run_job

pytestmark = pytest.mark.timeout(120)
HERE = str(Path(__file__).parent)


@pytest.fixture
def samples(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(HERE)
    module = importlib.import_module("job_samples")
    module.ended.clear()
    return module


@pytest.fixture
def running(samples: ModuleType, workspace: db.Database) -> ModuleType:
    """An open workspace in which the sample jobs can run."""
    return samples


def until(happened: Callable[[], object], seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not happened():
        assert time.monotonic() < end, "this did not happen in time"
        time.sleep(0.02)


def notes() -> list[str]:
    try:
        with db.read_session() as session:
            return list(session.scalars(sa.text("SELECT text FROM test_notes")))
    except sa.exc.DatabaseError:
        return []


def processes_of(job_id: str) -> list[int]:
    found = []
    for process in psutil.process_iter():
        try:
            if process.environ().get(process_tree.JOB_VARIABLE) == job_id:
                found.append(process.pid)
        except (psutil.Error, OSError):
            continue
    return found


# --- One job from start to end ------------------------------------------------------------------------------


def test_a_job_runs_in_its_own_process_and_ends(running: ModuleType) -> None:
    job_id = jobs.submit("test.count", {"to": 3}, title="Count to three")
    job = jobs.wait(job_id)
    assert (job.state, job.title) == (JobState.SUCCEEDED, "Count to three")
    assert job.result == {"counted": 3, "began_at": 0, "attempt": 1}
    assert (job.done, job.total, job.note) == (3, 3, "Step 3")
    assert job.seconds > 0 and job.finished_at and job.started_at
    assert notes() == [f"{job_id} {number}" for number in (1, 2, 3)]
    assert [(ended.id, ended.state) for ended in running.ended] == [(job_id, JobState.SUCCEEDED)]


def test_a_job_can_use_the_core_but_not_the_database(running: ModuleType, tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_text("Grüße", encoding="utf-8")
    digest = artifacts.put_file(file, "documents")
    job = jobs.wait(jobs.submit("test.core", {"digest": digest}, files=[digest]))
    assert job.state is JobState.SUCCEEDED, job.reason
    found = job.result
    assert found["is_job"] and found["temporary"]
    assert found["read"] == "Grüße"
    assert artifacts.exists(found["stored"])
    assert "Ada" in found["greeting"]
    assert found["rows"] == 499_500
    assert found["first_rows"] == [0, 1, 2]
    assert found["database"] == "core.no_database_in_job"
    assert found["refused"] == ["test.no", "The rule says no.", "Ask for something else."]
    assert "top level of a module" in found["lambda"]


def test_files_stay_as_long_as_the_job_needs_them(running: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "a").write_bytes(b"a")
    digest = artifacts.put_file(tmp_path / "a", "documents")
    job_id = jobs.submit("test.wait", {"seconds": 0.5}, files=[digest])
    assert [use.object_id for use in artifacts.users(digest)] == [job_id]
    jobs.wait(job_id)
    assert artifacts.users(digest) == ()


def test_a_job_that_is_not_saved_does_not_start(running: ModuleType) -> None:
    with pytest.raises(KeyError), db.session():
        job_id = jobs.submit("test.count", {"to": 1})
        raise KeyError
    with pytest.raises(jobs.JobNotFoundError):
        jobs.get(job_id)


def test_a_handler_can_be_tested_without_a_process(running: ModuleType) -> None:
    result, job = run_job("test.count", {"to": 4}, checkpoint=2)
    assert result == {"counted": 4, "began_at": 2, "attempt": 1}
    assert job.steps == [(3, 4, "Step 3"), (4, 4, "Step 4")]
    assert job.checkpoint == 4
    assert notes() == [f"{job.id} 3", f"{job.id} 4"]


def test_wrong_calls_say_what_is_wrong(running: ModuleType) -> None:
    with pytest.raises(LookupError, match="No handler for"):
        jobs.submit("test.nothing")
    with pytest.raises(ValueError, match=r"core\.artifacts"):
        jobs.submit("test.count", {"text": "a" * jobs.LARGEST})
    with pytest.raises(TypeError, match="top level"):
        jobs.handler("test.inner", title="Inner")(lambda job, payload: None)
    with pytest.raises(ValueError, match="already has a handler"):
        jobs.handler("test.count", title="Count")(running.wait)
    jobs.handler("test.count", title="Count", resumable=True, on_end=running.ended.append)(
        running.count
    )


# --- Crashes and errors ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["exit", "kill"])
def test_a_crash_ends_one_job_and_no_other(running: ModuleType, how: str) -> None:
    other = jobs.submit("test.wait", {"seconds": 2})
    until(lambda: jobs.get(other).state is JobState.RUNNING)
    crashed = jobs.wait(jobs.submit("test.crash", {"how": how}))
    assert crashed.state is JobState.FAILED
    assert crashed.code == "core.job_crashed"
    assert crashed.reason and "Crash" in crashed.reason and crashed.next_step
    assert jobs.wait(other).state is JobState.SUCCEEDED


def test_a_crash_is_tried_again_as_often_as_the_kind_allows(running: ModuleType) -> None:
    job = jobs.wait(jobs.submit("test.crash_twice"))
    assert (job.state, job.result) == (JobState.SUCCEEDED, 3)


def test_a_planned_error_keeps_its_words(running: ModuleType) -> None:
    job = jobs.wait(jobs.submit("test.error", {"planned": True}))
    assert (job.state, job.code) == (JobState.FAILED, "test.empty")
    assert (job.reason, job.next_step) == ("The file has no pages.", "Choose another file.")


def test_an_unplanned_error_does_not_show_its_text(
    running: ModuleType, caplog: pytest.LogCaptureFixture
) -> None:
    job = jobs.wait(jobs.submit("test.error", {"planned": False}))
    assert (job.state, job.code) == (JobState.FAILED, "core.job_error")
    assert job.reason and "ValueError" in job.reason
    assert "secret text" not in job.reason + caplog.text
    assert "job_samples.py" in caplog.text


def test_a_job_that_takes_too_long_is_ended(running: ModuleType) -> None:
    job = jobs.wait(jobs.submit("test.slow"))
    assert job.code == "core.job_too_long"
    assert job.reason and "1 seconds" in job.reason


@pytest.mark.skipif(sys.platform == "win32", reason="not run: Windows has no SIGSTOP")
def test_a_job_that_hangs_as_a_whole_is_ended(running: ModuleType) -> None:
    job = jobs.wait(jobs.submit("test.silent"))
    assert job.code == "core.job_silent"


# --- Stop, pause, go on ----------------------------------------------------------------------------------------


def test_cancel_stops_the_whole_tree_within_10_seconds(running: ModuleType) -> None:
    job_id = jobs.submit("test.tree")
    until(lambda: notes() and len(processes_of(job_id)) >= 3)
    folder = host.workspace().temp / "jobs" / job_id
    assert (folder / "left-behind.txt").exists() and Path(notes()[0]).exists()
    began = time.monotonic()
    assert jobs.cancel(job_id).stopping == "cancel"
    assert jobs.wait(job_id, 10).state is JobState.CANCELLED
    assert time.monotonic() - began < 10
    assert processes_of(job_id) == []
    assert not folder.exists() and not Path(notes()[0]).exists()


def test_cancel_is_quick_when_the_job_listens(running: ModuleType) -> None:
    job_id = jobs.submit("test.wait")
    until(lambda: jobs.get(job_id).done)
    began = time.monotonic()
    jobs.cancel(job_id)
    assert jobs.wait(job_id).state is JobState.CANCELLED
    assert time.monotonic() - began < 3
    assert jobs.cancel(job_id).state is JobState.CANCELLED  # a second click changes nothing


def test_cancel_also_ends_what_the_engine_does_for_the_job(running: ModuleType) -> None:
    job_id = jobs.submit("test.calls")
    until(lambda: jobs.get(job_id).state is JobState.RUNNING)
    time.sleep(1.5)
    jobs.cancel(job_id)
    assert jobs.wait(job_id, 10).state is JobState.CANCELLED
    assert notes() == ["the slow call ended"]


def test_cancel_before_the_start(running: ModuleType) -> None:
    first = jobs.submit("test.count", {"to": 1000, "pause": 0.05})
    second = jobs.submit("test.count", {"to": 1})  # waits, because one of this kind runs at a time
    assert jobs.get(second).state is JobState.QUEUED
    assert jobs.cancel(second).state is JobState.CANCELLED
    jobs.cancel(first)
    jobs.wait(first)
    assert not any(note.startswith(second) for note in notes())


def test_cancel_at_any_moment_of_the_start(running: ModuleType) -> None:
    for step in range(12):
        job_id = jobs.submit("test.wait")
        time.sleep(step * 0.08)
        jobs.cancel(job_id)
        assert jobs.wait(job_id, 10).state is JobState.CANCELLED


def test_pause_and_resume_go_on_from_the_last_point(running: ModuleType) -> None:
    job_id = jobs.submit("test.count", {"to": 30, "pause": 0.05})
    until(lambda: (jobs.get(job_id).done or 0) >= 3)
    jobs.pause(job_id)
    until(lambda: jobs.get(job_id).state is JobState.PAUSED)
    done = jobs.get(job_id).done
    assert processes_of(job_id) == []
    time.sleep(0.5)
    assert jobs.get(job_id).done == done
    jobs.resume(job_id)
    job = jobs.wait(job_id)
    assert job.result == {"counted": 30, "began_at": done, "attempt": 2}
    assert notes() == [f"{job_id} {number}" for number in range(1, 31)]


def test_a_pause_can_be_taken_back(running: ModuleType) -> None:
    job_id = jobs.submit("test.count", {"to": 20, "pause": 0.05})
    until(lambda: jobs.get(job_id).done)
    jobs.pause(job_id)
    jobs.resume(job_id)
    assert jobs.wait(job_id).state is JobState.SUCCEEDED
    assert len(notes()) == 20


def test_a_job_that_cannot_go_on_cannot_be_paused(running: ModuleType) -> None:
    job_id = jobs.submit("test.wait")
    until(lambda: jobs.get(job_id).state is JobState.RUNNING)
    with pytest.raises(jobs.JobStateError, match="cannot be paused"):
        jobs.pause(job_id)
    jobs.cancel(job_id)


def test_a_failed_job_starts_again(running: ModuleType) -> None:
    job_id = jobs.submit("test.error", {"planned": True})
    jobs.wait(job_id)
    assert jobs.start_again(job_id).reason is None
    job = jobs.wait(job_id)
    assert (job.state, job.attempt) == (JobState.FAILED, 2)
    done = jobs.submit("test.count", {"to": 1})
    jobs.wait(done)
    with pytest.raises(jobs.JobStateError, match="has already ended"):
        jobs.start_again(done)


# --- The engine stops ------------------------------------------------------------------------------------------


def test_after_a_killed_engine_jobs_go_on_or_say_why_not(
    samples: ModuleType, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both engines need the key of the workspace, so they share a secret store.
    monkeypatch.setenv("NX_TEST_SECRET_STORE", f"file:{tmp_path / 'secrets.json'}")
    if settings.database_url:
        pytest.skip("not run on PostgreSQL: the engine of this test makes its own SQLite file")
    engine = subprocess.Popen(
        [sys.executable, str(Path(HERE) / "job_engine.py"), str(settings.data_dir)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert engine.stdout
    ids = json.loads(engine.stdout.readline())
    assert len(processes_of(ids["tree"])) >= 3
    engine.kill()
    engine.wait()
    # Nothing goes on without an engine, not even what a job has started.
    until(lambda: not any(processes_of(job_id) for job_id in ids.values()))

    with TestClient(create_app(settings)):
        count = jobs.wait(ids["count"])
        assert count.state is JobState.SUCCEEDED
        assert count.attempt == 2 and count.result["began_at"] > 0
        saved = [int(note.split()[1]) for note in notes() if note.startswith(ids["count"])]
        assert sorted(set(saved)) == list(range(1, 41))
        assert len(saved) <= 41  # the step during which the engine was killed may be there twice
        for name in ("wait", "tree"):
            job = jobs.get(ids[name])
            assert (job.state, job.code) == (JobState.FAILED, "core.job_interrupted")
            assert job.reason and job.next_step == "Start it again."
        jobs.start_again(ids["wait"])
        until(lambda: jobs.get(ids["wait"]).done)
        jobs.cancel(ids["wait"])
        jobs.wait(ids["wait"])


def test_after_a_killed_engine_the_app_can_ask_before_jobs_go_on(
    samples: ModuleType, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NX_TEST_SECRET_STORE", f"file:{tmp_path / 'secrets.json'}")
    if settings.database_url:
        pytest.skip("not run on PostgreSQL: the engine of this test makes its own SQLite file")
    engine = subprocess.Popen(
        [sys.executable, str(Path(HERE) / "job_engine.py"), str(settings.data_dir)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert engine.stdout
    ids = json.loads(engine.stdout.readline())
    engine.kill()
    engine.wait()

    with TestClient(create_app(replace(settings, interrupted_jobs="ask"))):
        count = jobs.get(ids["count"])
        assert (count.state, count.code) == (JobState.PAUSED, "core.job_interrupted")
        assert count.reason and "Less than 2 minutes of work" in count.reason
        assert count.done and count.done < 40
        assert jobs.get(ids["wait"]).state is JobState.FAILED  # it cannot go on, so nobody is asked
        resumed = jobs.resume(ids["count"])
        assert (resumed.code, resumed.reason, resumed.next_step) == (None, None, None)
        done = jobs.wait(ids["count"])
        assert done.state is JobState.SUCCEEDED
        assert done.result["began_at"] >= count.done


def test_the_time_since_the_last_checkpoint_is_known(running: ModuleType) -> None:
    job_id = jobs.submit("test.wait", {"seconds": 2})
    until(lambda: jobs.get(job_id).done)
    runner = jobs.runner()
    assert isinstance(runner, job_runner.JobRunner)
    until(lambda: jobs.get(job_id).seconds > 1)
    runner._note_time(runner._clock.now())
    with db.read_session() as session:
        row = session.get_one(JobRow, job_id)
        assert row.seconds > 1 and row.saved_seconds == 0
    jobs.wait(job_id)


PROJECT = "01900000-0000-7000-8000-00000000000a"


def test_a_job_acts_in_the_name_of_whoever_started_it(running: ModuleType) -> None:
    projects = set()

    def act_as(caller: str | None, project_id: str | None) -> Any:
        projects.add((caller, project_id))
        return running.acting(caller)

    jobs.use_caller(running.who_acts, act_as)
    try:
        with running.acting("dana"):
            job_id = jobs.submit("test.who", {"start_another": True}, project_id=PROJECT)
        first = jobs.wait(job_id)
        # Modules start work of their own, in the name of nobody.
        assert {it for it in projects if it[0]} == {("dana", PROJECT)}, "and reaches no other"
        assert first.result[:2] == ["dana", "dana"]
        # What a job starts belongs to the same person.
        assert jobs.wait(first.result[2]).result == ["dana", "dana"]
        with running.acting("sam"):
            nobody = jobs.submit("test.error")
        assert jobs.wait(nobody).state is JobState.FAILED
        assert jobs.wait(jobs.submit("test.who")).result == [None, None]
    finally:
        jobs.use_caller(None)


def test_after_a_normal_restart_jobs_go_on(running: ModuleType) -> None:
    count = jobs.submit("test.count", {"to": 40, "pause": 0.05})
    waiting = jobs.submit("test.count", {"to": 1})
    lost = jobs.submit("test.wait")
    until(lambda: jobs.get(count).done and jobs.get(lost).done)
    engine, folder = host.current(), host.workspace().folder
    began = time.monotonic()
    engine.close()
    assert time.monotonic() - began < 8
    assert processes_of(count) == processes_of(lost) == []
    engine.open(folder)
    assert jobs.get(lost).code == "core.job_interrupted"
    job = jobs.wait(count)
    assert (job.state, job.attempt) == (JobState.SUCCEEDED, 2)
    assert len(notes()) == 40 or jobs.get(waiting).state is JobState.SUCCEEDED
    assert jobs.wait(waiting).state is JobState.SUCCEEDED


def test_a_job_that_takes_the_computer_down_again_and_again_is_given_up(
    running: ModuleType,
) -> None:
    job_id = jobs.submit("test.count", {"to": 1})
    jobs.wait(job_id)
    engine, folder = host.current(), host.workspace().folder
    with db.session() as session:
        session.execute(sa.text("UPDATE core_jobs SET state = 'running', interruptions = 5"))
    engine.close()
    engine.open(folder)
    assert jobs.get(job_id).code == "core.job_interrupted"


def test_a_job_of_a_part_that_is_gone_says_so(running: ModuleType) -> None:
    job_id = jobs.submit("test.count", {"to": 1})
    jobs.wait(job_id)
    engine, folder = host.current(), host.workspace().folder
    with db.session() as session:
        session.execute(sa.text("UPDATE core_jobs SET state = 'queued', kind = 'test.gone'"))
    engine.close()
    engine.open(folder)
    assert jobs.get(job_id).code == "core.job_kind_unknown"
    with pytest.raises(jobs.JobStateError, match="not in this version"):
        jobs.start_again(job_id)


# --- Two clicks, clocks and full disks ---------------------------------------------------------------------------


def test_two_clicks_make_one_job(running: ModuleType) -> None:
    first = jobs.submit("test.count", {"to": 1}, key="click-1")
    assert jobs.submit("test.count", {"to": 1}, key="click-1") == first
    jobs.wait(first)
    assert jobs.submit("test.count", {"to": 1}, key="click-1") == first
    assert jobs.submit("test.count", {"to": 1}, key="click-2") != first
    with pytest.raises(ValueError, match="used again"):
        jobs.submit("test.wait", key="click-1")


def test_hours_of_sleep_do_not_end_a_job(
    running: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = jobs.submit("test.count", {"to": 40, "pause": 0.05})
    until(lambda: jobs.get(job_id).done)
    before = time.monotonic
    monkeypatch.setattr("nx_engine.core.clock.time.monotonic", lambda: before() + 14 * 3600)
    job = jobs.wait(job_id)
    assert job.state is JobState.SUCCEEDED
    assert job.seconds < 60


def test_the_clock_stands_still_during_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1000.0
    monkeypatch.setattr("nx_engine.core.clock.time.monotonic", lambda: now)
    awake = clock.AwakeClock()
    now += 2
    assert awake.now() == 2
    now += 8 * 3600
    assert awake.now() == 2 + clock.LONGEST_STEP
    now -= 100
    assert awake.now() == 2 + clock.LONGEST_STEP


def test_a_full_disk_at_the_end_keeps_the_state_until_there_is_space(
    running: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_engine.core import job_runner

    monkeypatch.setattr(job_runner, "TRY_AGAIN", 0.5)
    job_id = jobs.submit("test.wait", {"seconds": 1})
    until(lambda: jobs.get(job_id).state is JobState.RUNNING)
    really = db.Database.session

    def full(self: db.Database) -> object:
        raise DiskFullError(Path("workspace"), 1)

    monkeypatch.setattr(db.Database, "session", full)
    job = jobs.wait(job_id)
    assert (job.state, job.is_saved) == (JobState.SUCCEEDED, False)
    answer = client.get(f"/api/v1/core/jobs/{job_id}").json()
    assert (answer["state"], answer["is_saved"]) == ("succeeded", False)
    assert any("Wait" in line for line in client.get("/api/v1/core/storage").json()["warnings"])
    monkeypatch.setattr(db.Database, "session", really)
    until(lambda: jobs.get(job_id).is_saved)
    assert jobs.get(job_id).state is JobState.SUCCEEDED
    assert [ended.id for ended in running.ended] == [job_id]


# --- The estimate ------------------------------------------------------------------------------------------------


def test_an_estimate_needs_history() -> None:
    from nx_engine.core.job_pipe import Progress
    from nx_engine.core.job_runner import _Live, _seconds_left

    kind = jobs.Kind(*["k", "K", lambda *_: None, True, 0, None, None, 1, None])  # type: ignore[arg-type]
    live = _Live("id", kind, "K", None, 0.0, 0.0, Path(), 0.0)
    for second in range(0, 9):
        live.progress = Progress(second * 10, 1000, None)
        live.samples.append((float(second), second * 10))
        assert _seconds_left(live, float(second)) is None
    live.progress = Progress(200, 1000, None)
    live.samples.append((20.0, 200))
    assert _seconds_left(live, 20.0) == pytest.approx(80)
    live.progress = Progress(200, None, None)
    assert _seconds_left(live, 20.0) is None


# --- Lists and routes --------------------------------------------------------------------------------------------


def test_the_routes_show_and_steer_jobs(running: ModuleType, client: TestClient) -> None:
    jobs.wait(jobs.submit("test.error", {"planned": True}))
    job_id = jobs.submit("test.count", {"to": 100, "pause": 0.05}, screen_path="/count")
    until(lambda: jobs.get(job_id).done)
    active = client.get("/api/v1/core/jobs", params={"state": "active"}).json()["items"]
    assert [(job["id"], job["state"], job["screen_path"]) for job in active] == [
        (job_id, "running", "/count")
    ]
    ended = client.get("/api/v1/core/jobs", params={"state": "ended", "limit": 1}).json()["items"]
    assert ended[0]["can_start_again"] and ended[0]["reason"] == "The file has no pages."
    assert client.post(f"/api/v1/core/jobs/{job_id}/pause").json()["stopping"] == "pause"
    until(lambda: jobs.get(job_id).state is JobState.PAUSED)
    assert client.post(f"/api/v1/core/jobs/{job_id}/resume").json()["state"] in (
        "queued",
        "running",
    )
    client.post(f"/api/v1/core/jobs/{job_id}/cancel")
    assert jobs.wait(job_id).state is JobState.CANCELLED
    again = client.post(f"/api/v1/core/jobs/{job_id}/start-again").json()
    assert again["state"] in ("queued", "running")
    client.post(f"/api/v1/core/jobs/{job_id}/cancel")
    missing = client.get("/api/v1/core/jobs/01900000-0000-7000-8000-000000000000")
    assert (missing.status_code, missing.json()["code"]) == (404, "core.job_not_found")
    assert len(jobs.find(PageRequest(), kind="test.count").items) == 1


def test_a_workspace_with_work_that_would_be_lost_stays_open(
    running: ModuleType, client: TestClient, tmp_path: Path
) -> None:
    job_id = jobs.submit("test.wait")
    until(lambda: jobs.get(job_id).state is JobState.RUNNING)
    answer = client.post("/api/v1/core/workspaces", json={"name": "Other"})
    assert (answer.status_code, answer.json()["code"]) == (409, "core.workspace_busy")
    jobs.cancel(job_id)
    jobs.wait(job_id)
    assert client.post("/api/v1/core/workspaces", json={"name": "Other"}).status_code == 201


def test_without_a_workspace_the_error_says_so() -> None:
    with pytest.raises(NotAvailableError):
        jobs.get("01900000-0000-7000-8000-000000000000")


@pytest.fixture(autouse=True)
def nothing_is_left_running() -> Iterator[None]:
    yield
    left = [
        process
        for process in psutil.Process().children(recursive=True)
        if "job_process" in " ".join(process.cmdline())
    ]
    assert left == []

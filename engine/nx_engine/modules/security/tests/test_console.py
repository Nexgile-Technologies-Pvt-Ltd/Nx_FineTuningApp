"""The admin console (E20.10): each part once switched off, the age of values, long actions, two
admins at once, and the command for the time when the console is down."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.compute import Compute, Target, TargetKind
from nx_engine.contracts.router import GatewayState, Router
from nx_engine.contracts.security import AuditUnavailableError, SecretStoreState
from nx_engine.contracts.serving import EndpointState, Serving
from nx_engine.core import backup_watch, db, disks, host, jobs, registry
from nx_engine.core import workspace as files
from nx_engine.core.api import create_app
from nx_engine.core.backup_place import BackupsOffError
from nx_engine.core.errors import AppError
from nx_engine.core.settings import Settings
from nx_engine.core.types import utc_now
from nx_engine.fakes.compute import FakeCompute
from nx_engine.modules.security.console import command, tasks
from nx_engine.modules.security.console.service import _of_the_server, console, state_file
from nx_engine.modules.security.console.watch import (
    EVERY,
    TIME_LIMIT,
    Answer,
    Check,
    Part,
    PartState,
    Watch,
)
from nx_engine.modules.security.identity.roles import Role
from nx_engine.modules.security.service import for_workspace
from nx_engine.modules.security.tests.team_server import CLAIMS, TeamServer, as_server, running
from nx_engine.testing import BASE_URL

API = "/api/v1/security/console"
FINE = Answer(PartState.WORKS, "It works.")
BROKEN = Answer(PartState.BROKEN, "It is broken.", "Repair it.")

# -- how the parts are asked ------------------------------------------------------------------ #


class Parts:
    """Two parts whose answers a test chooses."""

    def __init__(self, **more: Any) -> None:
        self.now = datetime(2026, 12, 25, 12, tzinfo=UTC)
        self.answer: Callable[[], Answer] = lambda: FINE
        self.told: list[tuple[str, PartState]] = []
        checks = [
            Check("first", "First", lambda: self.answer()),
            Check("second", "Second", lambda: FINE),
        ]
        self.watch = Watch(checks, tell=self._tell, now=lambda: self.now, **more)

    def _tell(self, part: Part, answer: Answer) -> None:
        self.told.append((part.check.id, answer.state))

    def ask(self) -> list[Part]:
        self.watch.ask()
        return self.watch.parts()


def _raise(error: Exception) -> Callable[..., Any]:
    def ask(*_: Any, **__: Any) -> Any:
        raise error

    return ask


def test_a_part_that_hangs_does_not_stop_the_others() -> None:
    parts, go_on = Parts(time_limit=0.2), threading.Event()
    parts.ask()
    answered = parts.now

    def hang() -> Answer:
        go_on.wait(10)
        return FINE

    parts.answer = hang
    parts.now += timedelta(minutes=1)
    first, second = parts.ask()
    assert first.answer and first.answer.state is PartState.NO_ANSWER
    assert first.at == answered, "the age is that of the last real answer"
    assert second.answer == FINE
    assert second.at == parts.now

    go_on.set()
    parts.answer = lambda: FINE
    _until(lambda: parts.watch.parts()[0].answer == FINE)
    first, _ = parts.ask()
    assert first.last_problem, "it works again, and the last problem stays"
    assert parts.told == [("first", PartState.NO_ANSWER), ("first", PartState.WORKS)]


def test_a_part_that_hangs_is_not_asked_twice() -> None:
    parts, go_on, asked = Parts(time_limit=0.05), threading.Event(), []

    def hang() -> Answer:
        asked.append(1)
        go_on.wait(10)
        return FINE

    parts.answer = hang
    for _ in range(3):
        parts.ask()
    assert len(asked) == 1
    go_on.set()


def test_the_last_problem_stays_with_its_time() -> None:
    parts = Parts()
    parts.answer = lambda: BROKEN
    broken_at = parts.now
    parts.ask()
    parts.answer = lambda: FINE
    parts.now += timedelta(hours=1)
    first, _ = parts.ask()
    assert first.last_problem
    assert (first.last_problem.at, first.last_problem.says) == (broken_at, "It is broken.")


def test_an_error_of_another_module_shows_no_content() -> None:
    class DocumentError(AppError):
        code = "sources.unreadable"
        title = "This document cannot be read"

    parts = Parts()
    parts.answer = _raise(DocumentError("“Kündigung Meier.pdf” is damaged.", next_step="x"))
    first, _ = parts.ask()
    assert first.answer and first.answer.state is PartState.BROKEN
    assert "Meier" not in f"{first.answer} {first.last_problem}"
    assert "sources.unreadable" in first.answer.says

    parts.answer = _raise(ValueError("Meier"))
    first, _ = parts.ask()
    assert first.answer and "ValueError" in first.answer.says
    assert "Meier" not in f"{first.answer} {first.last_problem}"


def test_the_screen_does_not_wait_for_a_part_that_hangs() -> None:
    parts, go_on = Parts(), threading.Event()

    def hang() -> Answer:
        go_on.wait(10)
        return FINE

    parts.answer = hang
    started = time.monotonic()
    parts.watch.ask_if_old(wait=0.1)
    assert time.monotonic() - started < 2
    assert parts.watch.parts()[0].answer is None, "not known yet"
    go_on.set()


def test_a_problem_shows_up_within_a_minute() -> None:
    assert EVERY + TIME_LIMIT <= 60


def _until(true: Callable[[], bool], seconds: float = 5) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.01)


# -- each part switched off once ---------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _store_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_TEST_SECRET_STORE", "memory")


def states(client: TestClient) -> dict[str, dict[str, Any]]:
    """All parts, asked now."""
    answer = client.post(f"{API}/ask")
    assert answer.status_code == 200, answer.text
    return {part["id"]: part for part in answer.json()}


type Break = Callable[[pytest.MonkeyPatch], None]


def _database(patch: pytest.MonkeyPatch) -> None:
    gone = db.WorkspaceDamagedError()
    patch.setattr(type(host.current()), "not_ready", lambda self: gone)


def _storage(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(disks, "free_bytes", lambda folder: 1_000_000)


def _activity_log(patch: pytest.MonkeyPatch) -> None:
    for_workspace().audit._missed = 3


def _secrets(patch: pytest.MonkeyPatch) -> None:
    secrets = for_workspace().secrets
    locked = replace(
        secrets.status(),
        state=SecretStoreState.LOCKED,
        reason="It is locked.",
        next_step="Open it.",
    )
    patch.setattr(secrets, "status", lambda: locked)


def _encryption(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(for_workspace(), "_files", None)


def _connections(patch: pytest.MonkeyPatch) -> None:
    for_workspace().egress.set_offline(True)


def _jobs(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(jobs.runner(), "not_saved", lambda: ["Train Claims triage"])


def _gateway(patch: pytest.MonkeyPatch) -> None:
    router = registry.get(Router)
    failed = replace(router.status(), state=GatewayState.FAILED, reason="It stopped.")
    patch.setattr(router, "status", lambda: failed)


def _model_servers(patch: pytest.MonkeyPatch) -> None:
    class Failed:
        state = EndpointState.FAILED

    patch.setattr(registry.get(Serving), "endpoints", lambda: [Failed()])


@pytest.mark.parametrize(
    ("part", "switch_off", "state"),
    [
        ("database", _database, "broken"),
        ("storage", _storage, "care"),
        ("activity_log", _activity_log, "broken"),
        ("encryption", _encryption, "broken"),
        ("secrets", _secrets, "care"),
        ("connections", _connections, "off"),
        ("jobs", _jobs, "broken"),
        ("gateway", _gateway, "broken"),
        ("model_servers", _model_servers, "broken"),
    ],
)
def test_each_part_that_is_switched_off_shows_up(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    part: str,
    switch_off: Break,
    state: str,
) -> None:
    if part == "encryption" and db.current().file is None:
        pytest.skip("On PostgreSQL the provider encrypts, and the console says so")
    before = states(client)
    assert before[part]["state"] != state
    switch_off(monkeypatch)
    console().watch.ask()
    after = {it["id"]: it for it in client.get(API).json()["parts"]}
    assert after[part]["state"] == state
    assert after[part]["says"]
    if state != "off":
        assert after[part]["next_step"], "it names the next step"


@pytest.fixture
def gpus(client: TestClient) -> FakeCompute:
    """A computer with a made-up GPU."""
    compute = FakeCompute()
    registry.current().provide(Compute, compute)
    return compute


def test_a_gpu_that_is_gone_shows_up(client: TestClient, gpus: FakeCompute) -> None:
    assert states(client)["gpu"]["state"] == "works"
    capacity = client.get(API).json()["capacity"]
    (gpu,) = gpus.machine.gpus
    assert [it["name"] for it in capacity["gpus"]] == [gpu.name]
    total, used, free = (
        int(capacity["gpus"][0][f"{it}_bytes"]) for it in ("total", "used", "free")
    )
    assert total == used + free == gpu.memory_total_bytes
    assert (capacity["runs_at_work"], capacity["runs_waiting"]) == (0, 0)

    gpus.machine = replace(gpus.machine, gpus=())
    part = states(client)["gpu"]
    assert part["state"] == "broken"
    assert gpu.name in part["says"]
    assert part["next_step"]


def test_a_server_with_gpus_that_does_not_answer(
    client: TestClient, gpus: FakeCompute, monkeypatch: pytest.MonkeyPatch
) -> None:
    silent = Target(id="1", kind=TargetKind.SSH, name="gpu-1", is_reachable=False)
    monkeypatch.setattr(gpus, "targets", lambda: [silent])
    part = states(client)["gpu"]
    assert (part["state"], part["says"]) == ("care", "1 GPU server does not answer.")


def test_all_parts_of_a_new_workspace_are_shown(client: TestClient) -> None:
    client.post(f"{API}/ask")
    view = client.get(API).json()
    assert [part["id"] for part in view["parts"]] == [
        "database", "storage", "activity_log", "encryption", "secrets", "connections",
        "log_export", "jobs", "gpu", "gateway", "model_servers", "modules",
    ]  # fmt: skip
    assert all(part["answered_at"] for part in view["parts"])
    assert view["version"]
    assert view["capacity"]["measured_at"]
    assert view["is_server"] is False


def test_the_console_answers_without_a_workspace(settings: Settings) -> None:
    """The database cannot be opened, and the console is where the admin looks."""
    if settings.database_url:
        pytest.skip(
            "PostgreSQL has no file to damage. `engine/tests/test_server.py` switches it off"
        )
    with TestClient(create_app(settings)):
        file = host.workspace().database
    file.write_bytes(b"This is not a database." * 500)
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings), BASE_URL, headers=headers) as client:
        assert host.current().problem
        answer = client.get(API)
        assert answer.status_code == 200, answer.text
        view = answer.json()
    found = {part["id"]: part for part in view["parts"]}
    assert found["database"]["state"] == "broken"
    assert found["database"]["next_step"]
    assert found["modules"]["state"] == "care", "a part that needs no database still answers"
    assert all(part["says"] for part in view["parts"]), "and every other part says why not"
    assert view["backups"] is None
    assert view["running"] == view["latest"] == []


def test_a_change_of_a_part_is_in_the_activity_log(
    on_sqlite: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = on_sqlite
    states(client)
    with monkeypatch.context() as patch:
        _jobs(patch)
        states(client)
        states(client)
    states(client)
    found = [
        (entry.action, entry.object_id, entry.actor.name)
        for entry in for_workspace().audit.all()
        if entry.action.startswith("security.part_")
    ]
    assert found == [
        ("security.part_stopped_working", "jobs", "Nx FineTuningApp"),
        ("security.part_works_again", "jobs", "Nx FineTuningApp"),
    ]


def test_the_end_of_the_app_is_no_alert(
    on_sqlite: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The jobs end before the console does, and it may ask in between."""
    states(on_sqlite)
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_runner", None)
        console().watch.ask()
        (part,) = (it for it in console().watch.parts() if it.check.id == "jobs")
        assert part.answer and part.answer.says == "The app is closing."
    assert "could not be found out" not in caplog.text
    actions = {entry.action for entry in for_workspace().audit.all()}
    assert "security.part_stopped_working" not in actions


def test_no_content_is_visible(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "Kündigung-Meier"
    job = jobs.submit(tasks.CHECK_LOG, {"by": "Admin"}, title=f"Read {secret}.pdf")
    jobs.wait(job)
    monkeypatch.setattr(jobs.runner(), "not_saved", lambda: [f"Read {secret}.pdf"])
    for_workspace().audit.record("sources.read", "document", "1", {"name": secret})
    states(client)
    assert secret not in client.get(API).text
    assert secret not in state_file(host.packs_dir().parent).read_text("utf-8")


# -- actions --------------------------------------------------------------------------------------- #


def done(client: TestClient) -> list[tuple[str, str]]:
    return [(it["action"], it["result"]) for it in client.get(API).json()["latest"]]


def test_the_log_is_checked_as_a_job(client: TestClient) -> None:
    answer = client.post(f"{API}/actions/check_log")
    assert answer.status_code == 202, answer.text
    job = jobs.wait(answer.json()["job_id"])
    assert job.result["good"] is True
    assert done(client)[:2] == [
        ("security.console_log_check", "succeeded"),
        ("security.console_log_check", "started"),
    ]


def test_the_second_admin_sees_the_action_of_the_first(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A job that waits stays a job that waits.
    monkeypatch.setattr(jobs.runner(), "added", lambda job_id, kind: None)
    first = client.post(f"{API}/actions/check_log").json()
    second = client.post(f"{API}/actions/check_log").json()
    assert second["job_id"] == first["job_id"]
    assert second["started_by"] == first["started_by"] == "Local user"
    shown = client.get(API).json()
    assert [it["job_id"] for it in shown["running"]] == [first["job_id"]]
    assert done(client).count(("security.console_log_check", "started")) == 1


def test_nothing_starts_without_the_activity_log(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(for_workspace().audit, "record", _raise(AuditUnavailableError("Full.")))
    assert client.post(f"{API}/actions/check_log").status_code == 503
    monkeypatch.undo()
    assert client.get(API).json()["running"] == []


@pytest.fixture
def on_sqlite(client: TestClient) -> TestClient:
    if db.current().file is None:
        pytest.skip("The desktop app encrypts SQLite only, and here it runs on PostgreSQL")
    return client


def test_a_copy_is_tested(on_sqlite: TestClient) -> None:
    client = on_sqlite
    refused = client.post(f"{API}/actions/test_backup")
    assert refused.status_code == 409
    assert refused.json()["code"] == "security.no_backup"
    workspace = host.workspace()
    from nx_engine.modules.security.service import keeper

    copy = files.back_up(workspace, keeper().unlocked or db.PLAIN, reason="daily")
    shown = client.get(API).json()["backups"]
    assert (shown["count"], shown["tested_at"]) == (1, None)

    jobs.wait(client.post(f"{API}/actions/test_backup").json()["job_id"])
    shown = client.get(API).json()["backups"]
    assert shown["test_was_good"] is True
    assert shown["tested_at"]

    text = bytearray(copy.file.read_bytes())
    text[len(text) // 2 : len(text) // 2 + 200] = bytes(200)
    copy.file.write_bytes(text)
    job = jobs.wait(client.post(f"{API}/actions/test_backup").json()["job_id"])
    assert job.result["good"] is False
    assert client.get(API).json()["backups"]["test_was_good"] is False
    assert done(client)[0] == ("security.console_backup_test", "failed")


def test_the_desktop_app_has_nobody_to_sign_out(client: TestClient) -> None:
    answer = client.post(f"{API}/sign-everybody-out")
    assert answer.status_code == 409


# -- on the team server ------------------------------------------------------------------------------ #


@pytest.fixture
def server(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TeamServer]:
    with running(as_server(settings, monkeypatch), monkeypatch) as opened:
        yield opened


def test_only_admins_see_the_console(server: TeamServer) -> None:
    admin = server.everywhere("ada", Role.ADMIN)
    for name, role in (("eve", Role.BUILDER), ("rob", Role.APPROVER), ("vic", Role.VIEWER)):
        somebody = server.add(name, (role, CLAIMS))
        assert server.ask(somebody, "GET", "security/console").status_code == 403
        assert server.ask(somebody, "POST", "security/console/ask").status_code == 403
    here = server.add("local", (Role.ADMIN, CLAIMS))
    assert server.ask(here, "GET", "security/console").status_code == 403, "of one project only"
    view = server.ask(admin, "GET", "security/console").json()
    assert view["people_sign_in"] is True
    assert "sign_in" in {part["id"] for part in view["parts"]}


def test_everybody_else_is_signed_out(server: TeamServer) -> None:
    admin = server.everywhere("ada", Role.ADMIN)
    answer = server.ask(admin, "POST", "security/console/sign-everybody-out")
    assert answer.json() == {"count": 0}
    latest = server.ask(admin, "GET", "security/console").json()["latest"][0]
    assert (latest["by"], latest["action"]) == ("Ada", "security.console_everybody_signed_out")


# -- the command ---------------------------------------------------------------------------------------- #


def test_the_command_gives_the_same_information(
    on_sqlite: TestClient, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    shown = states(on_sqlite)
    assert command.main(["--data-dir", str(settings.data_dir)]) == 0, capsys.readouterr().out
    text = capsys.readouterr().out
    for part in shown.values():
        assert part["title"] in text
        assert part["says"] in text
    assert "seconds ago" in text or "second ago" in text
    assert "Backups" in text


@pytest.mark.usefixtures("on_sqlite")
def test_two_screens_ask_at_the_same_time(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    threads = [threading.Thread(target=console().watch.ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert "not written down" not in caplog.text
    assert command.written_down(state_file(settings.data_dir), utc_now(), is_server=True)[1]


def test_the_command_says_that_the_engine_stands_still(
    client: TestClient, settings: Settings
) -> None:
    states(client)
    file = state_file(settings.data_dir)
    lines, good = command.written_down(file, utc_now() + timedelta(minutes=14), is_server=True)
    text = "\n".join(lines)
    assert not good
    assert "14 minutes ago" in text
    assert "stands still" in text


def test_the_command_without_an_engine(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert command.main(["--data-dir", str(tmp_path)]) == 1
    assert "has not written down anything" in capsys.readouterr().out
    assert command.main([], environment={}) == 1
    assert "is not set" in capsys.readouterr().out
    state_file(tmp_path).write_text("{", "utf-8")
    assert command.main(["--data-dir", str(tmp_path)]) == 1


def test_the_command_shows_a_broken_part(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _jobs(monkeypatch)
    states(client)
    lines, good = command.written_down(state_file(settings.data_dir), utc_now(), is_server=False)
    assert not good
    assert any("BROKEN" in line and "Background jobs" in line for line in lines)
    assert "Triage" not in json.dumps(lines)


def test_the_backups_of_a_team_server_come_from_the_core() -> None:
    made = SimpleNamespace(result={"snapshot_at": "2026-12-25T02:00:00Z", "size": 5_000})
    tried = SimpleNamespace(finished_at=datetime(2026, 12, 20, 3, 0, tzinfo=UTC))
    status = backup_watch.Status(
        is_on=True, last_backup=cast(Any, made), last_test=cast(Any, tried)
    )
    good = _of_the_server(status)
    assert (good.count, good.last_size_bytes, good.test_was_good) == (None, 5_000, True)
    assert good.says.startswith("The copies hold the database and the stored files")
    failed = replace(
        status,
        problems=[backup_watch.BackupTestFailedError("A piece is damaged.", next_step="Look.")],
    )
    bad = _of_the_server(failed)
    assert (bad.says, bad.next_step, bad.test_was_good) == ("A piece is damaged.", "Look.", False)
    none = _of_the_server(backup_watch.Status(is_on=False, problems=[BackupsOffError()]))
    assert (none.count, none.last_at, none.test_was_good) == (0, None, None)
    assert none.next_step

"""The team server (R2): the engine on PostgreSQL and object storage. Needs NX_TEST_POSTGRES_URL."""

from __future__ import annotations

import contextlib
import importlib
import io
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.core import artifacts, db, host, jobs, outside, server, server_settings
from nx_engine.core.api import SignInMissingError, create_app
from nx_engine.core.modules import ModuleInfo, enabled_modules
from nx_engine.core.object_storage import ObjectStore, StorageUnreachableError
from nx_engine.core.server_settings import SettingsMissingError
from nx_engine.core.settings import Bucket, DatabaseServer, ServerSettings, Settings
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import PLAYED

TOKEN = "a made-up token with more than 32 characters"
SIGNED_IN = {"Authorization": f"Bearer {TOKEN}"}


class Door:
    """Stands between the engine and its database or storage, and can be shut, as when a network fails."""

    def __init__(self, host_name: str, port: int) -> None:
        self._target = (host_name, port)
        self._links: list[socket.socket] = []
        self.is_open = True
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                near, _ = self._listener.accept()
                if not self.is_open:
                    near.close()
                    continue
                far = socket.create_connection(self._target)
                self._links += [near, far]
                for source, goal in ((near, far), (far, near)):
                    threading.Thread(target=self._pass_on, args=(source, goal), daemon=True).start()

    def _pass_on(self, source: socket.socket, goal: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                goal.sendall(data)
        for link in (source, goal):
            with contextlib.suppress(OSError):
                link.shutdown(socket.SHUT_RDWR)

    def shut(self) -> None:
        self.is_open = False
        while self._links:
            link = self._links.pop()
            with contextlib.suppress(OSError):
                link.shutdown(socket.SHUT_RDWR)
            link.close()

    def close(self) -> None:
        self.shut()
        self._listener.close()


@pytest.fixture(scope="module")
def storage_port() -> Iterator[int]:
    """An S3-compatible server on this computer. It keeps everything in memory."""
    from botocore.session import get_session
    from moto.server import ThreadedMotoServer

    storage = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    storage.start()
    _, port = storage.get_host_and_port()
    client = get_session().create_client(
        "s3",
        region_name="us-east-1",
        endpoint_url=f"http://127.0.0.1:{port}",
        aws_access_key_id="made-up",
        aws_secret_access_key="made-up",
    )
    client.create_bucket(Bucket="files")
    yield port
    storage.stop()


@pytest.fixture
def doors(empty_postgres: str, storage_port: int) -> Iterator[dict[str, Door]]:
    address = sa.make_url(empty_postgres)
    found = {
        "database": Door(address.host or "localhost", address.port or 5432),
        "storage": Door("127.0.0.1", storage_port),
    }
    yield found
    for door in found.values():
        door.close()


@pytest.fixture
def settings(empty_postgres: str, doors: dict[str, Door], tmp_path: Path) -> Settings:
    address = sa.make_url(with_a_user_of_its_own(empty_postgres))
    installation = f"tests/{address.database}"
    database = DatabaseServer(
        host="127.0.0.1",
        port=doors["database"].port,
        name=address.database or "",
        user=address.username or "",
        password=str(address.password),
        encrypted=False,
    )
    bucket = Bucket(
        name="files",
        prefix=installation,
        endpoint=f"http://127.0.0.1:{doors['storage'].port}",
        access_key="made-up",
        secret_key="made-up",
    )
    return Settings(
        data_dir=tmp_path / "data",
        token=TOKEN,
        allow_fakes=True,
        disable_modules=PLAYED,
        server=ServerSettings(installation=installation, database=database, bucket=bucket),
    )


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "LOOK_EVERY", 0.1)


def modules(settings: Settings) -> list[ModuleInfo]:
    return list(enabled_modules(settings.enable_modules, settings.disable_modules))


@contextlib.contextmanager
def running(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app, "http://nx.example.com", headers=SIGNED_IN) as client:
        yield client


def ready(client: TestClient) -> str:
    """`ready`, or the code of the reason why not. Kubernetes asks without a token."""
    answer = client.get("/health/ready", headers={"Authorization": ""})
    assert answer.status_code == (200 if answer.json()["status"] == "ready" else 503)
    return str(answer.json().get("code", "ready"))


def until(happened: Callable[[], object], seconds: float = 30) -> None:
    end = time.monotonic() + seconds
    while not happened():
        assert time.monotonic() < end, "this did not happen in time"
        time.sleep(0.05)


# --- Running ---------------------------------------------------------------------------------------------------


def test_a_server_keeps_everything_when_its_folder_is_new(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.migrate(settings, modules(settings))
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    importlib.import_module("job_samples")
    with running(settings) as client:
        assert ready(client) == "ready"
        made = client.post("/api/v1/hello/greetings", json={"name": "Zoë"})
        assert made.status_code == 201
        workspace_id = client.get("/api/v1/core/status").json()["workspace"]["id"]
        digest = artifacts.put(io.BytesIO(b"a made-up document"), "documents")
        artifacts.use(digest, "tests.thing", "1", label="A thing")
        # The process of a job reads and writes in the same storage.
        copied = jobs.wait(jobs.submit("test.core", {"digest": digest}))
        assert copied.state is jobs.JobState.SUCCEEDED, copied.reason
        assert not any((host.workspace().artifacts).rglob("*"))
    with running(replace(settings, data_dir=tmp_path / "another pod")) as client:
        assert ready(client) == "ready"
        assert client.get("/api/v1/core/status").json()["workspace"]["id"] == workspace_id
        greetings = client.get("/api/v1/hello/greetings").json()["items"]
        assert "Zoë" in [it["name"] for it in greetings]
        with artifacts.open(digest) as file:
            assert file.read() == b"a made-up document"


def test_only_health_answers_without_the_token(settings: Settings) -> None:
    server.migrate(settings, modules(settings))
    with running(settings) as client:
        nobody = {"Authorization": ""}
        assert client.get("/health/live", headers=nobody).status_code == 200
        assert client.get("/api/v1/core/status", headers=nobody).status_code == 401
        assert client.get("/health/../api/v1/core/status", headers=nobody).status_code == 401
        refused = client.post("/api/v1/core/workspaces", json={"name": "Another"})
        assert (refused.status_code, refused.json()["code"]) == (409, "core.desktop_only")
        [only] = client.get("/api/v1/core/workspaces").json()
        assert only["is_open"]


def test_with_sign_in_the_login_decides_who_gets_in(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = "made-up-setup-code-0123456789"
    monkeypatch.setenv("NX_SETUP_CODE", code)
    assert settings.server
    settings = replace(settings, token="", server=replace(settings.server, sign_in=True))
    server.migrate(settings, modules(settings))
    greetings = "/api/v1/hello/greetings"
    with TestClient(create_app(settings), "http://nx.example.com") as client:
        assert ready(client) == "ready"
        assert host.current().mode == "server"
        for given in ("", "Bearer ", f"Bearer {TOKEN}", f"Bearer {code}"):
            answer = client.get(greetings, headers={"Authorization": given})
            assert (answer.status_code, code in answer.text) == (
                403 if code in given else 401,
                False,
            )
        setup = client.get("/api/v1/security/identity", headers={"Authorization": f"Bearer {code}"})
        assert setup.status_code == 200, setup.text


def test_sign_in_without_the_module_that_checks_it_does_not_start(settings: Settings) -> None:
    assert settings.server
    without = replace(
        settings,
        disable_modules=settings.disable_modules | {"security"},
        server=replace(settings.server, sign_in=True),
    )
    with pytest.raises(SignInMissingError):
        create_app(without)


def test_a_server_waits_for_the_migration_and_then_starts_by_itself(settings: Settings) -> None:
    with running(settings) as client:
        assert ready(client) == "core.database_not_upgraded"
        assert client.get("/health/live").status_code == 200
        answer = client.get("/api/v1/hello/greetings")
        assert (answer.status_code, answer.json()["code"]) == (503, "core.database_not_upgraded")
        server.migrate(settings, modules(settings))
        until(lambda: ready(client) == "ready")
        assert client.get("/api/v1/hello/greetings").status_code == 200


@pytest.mark.parametrize("part", ["database", "storage"])
def test_the_part_that_cannot_be_reached_is_named_at_the_start_and_later(
    part: str, settings: Settings, doors: dict[str, Door]
) -> None:
    server.migrate(settings, modules(settings))
    doors[part].shut()
    with running(settings) as client:
        assert ready(client) == f"core.{part}_unreachable"
        doors[part].is_open = True
        until(lambda: ready(client) == "ready")
        client.post("/api/v1/hello/greetings", json={"name": "Ada"})
        doors[part].shut()
        until(lambda: ready(client) == f"core.{part}_unreachable")
        assert client.get("/health/live").status_code == 200
        doors[part].is_open = True
        until(lambda: ready(client) == "ready")
        assert len(client.get("/api/v1/hello/greetings").json()["items"]) == 1


def test_a_database_that_does_not_answer_at_all_is_noticed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.migrate(settings, modules(settings))
    with running(settings) as client:
        assert ready(client) == "ready"
        stuck = threading.Event()
        monkeypatch.setattr(server.EngineLock, "is_held", lambda _self: stuck.wait(20))
        monkeypatch.setattr(server, "SILENT_AFTER", 0.5)
        until(lambda: ready(client) == "core.database_unreachable")
        stuck.set()


# --- Two of them ------------------------------------------------------------------------------------------------


def test_a_second_engine_waits_until_the_first_has_stopped(settings: Settings) -> None:
    server.migrate(settings, modules(settings))
    assert settings.server
    first = server.EngineLock(settings.server)
    first.take()
    with running(settings) as client:
        assert ready(client) == "core.database_in_use"
        first.release()
        until(lambda: ready(client) == "ready")


def test_an_engine_whose_place_was_taken_stops_working(
    settings: Settings, doors: dict[str, Door], empty_postgres: str
) -> None:
    server.migrate(settings, modules(settings))
    assert settings.server
    real = sa.make_url(empty_postgres)
    direct = replace(settings.server.database, host=real.host or "", port=real.port or 5432)
    other = server.EngineLock(replace(settings.server, database=direct))
    with running(settings) as client:
        doors["database"].shut()
        until(lambda: ready(client) == "core.database_unreachable")
        until(lambda: _takes(other))
        doors["database"].is_open = True
        until(lambda: ready(client) == "core.database_in_use")
        assert host.current().workspace is None
        other.release()
        until(lambda: ready(client) == "ready")


def _takes(lock: server.EngineLock) -> bool:
    try:
        lock.take()
    except server.OtherEngineError:
        return False
    return True


def test_another_installation_cannot_use_the_same_database(settings: Settings) -> None:
    server.migrate(settings, modules(settings))
    assert settings.server
    second = replace(settings, server=replace(settings.server, installation="other/nx"))
    with pytest.raises(server.OtherInstallationError, match="belongs to the installation “tests/"):
        server.migrate(second, modules(second))
    [database, storage, folder] = server.check(second)
    assert isinstance(database.problem, server.OtherInstallationError)
    assert storage.problem is None and folder.problem is None
    with running(second) as client:
        assert ready(client) == "core.other_installation"


# --- Before the start ---------------------------------------------------------------------------------------------


def test_a_failed_migration_changes_nothing(
    settings: Settings, empty_postgres: str, tmp_path: Path
) -> None:
    known = modules(settings)
    server.migrate(settings, known)
    [hello, cost] = [
        next(module for module in known if module.name == name) for name in ("hello", "cost")
    ]
    later = _later_version(hello, tmp_path, "op.execute('CREATE TABLE hello_new (id INT)')")
    broken = _later_version(cost, tmp_path, "op.execute('SELECT * FROM nowhere')")
    engine = sa.create_engine(empty_postgres)
    before = sorted(sa.inspect(engine).get_table_names())
    with pytest.raises(server.MigrationFailedError, match=r"nothing in it was changed.*nowhere"):
        server.migrate(settings, [later, broken])
    assert sorted(sa.inspect(engine).get_table_names()) == before
    engine.dispose()
    with running(settings) as client:  # the old version still starts
        assert ready(client) == "ready"


def _later_version(module: ModuleInfo, folder: Path, step: str) -> ModuleInfo:
    versions = folder / module.name / "migrations"
    shutil.copytree(module.migrations, versions, ignore=shutil.ignore_patterns("__pycache__"))
    [newest] = db._newest(module)
    (versions / f"{module.name}_9999_step.py").write_text(
        f"from alembic import op\nrevision = '{module.name}_9999'\ndown_revision = {newest!r}\n"
        f"branch_labels = None\ndepends_on = None\ndef upgrade():\n    {step}\n"
    )
    return replace(module, path=versions.parent)


def test_two_migrations_at_once_do_the_work_once(settings: Settings) -> None:
    problems: list[BaseException] = []

    def run() -> None:
        try:
            server.migrate(settings, modules(settings))
        except BaseException as error:
            problems.append(error)

    both = [threading.Thread(target=run) for _ in range(2)]
    for thread in both:
        thread.start()
    for thread in both:
        thread.join()
    assert problems == []
    with running(settings) as client:
        assert ready(client) == "ready"


def test_the_check_names_each_thing_that_is_missing(
    settings: Settings, doors: dict[str, Door]
) -> None:
    assert [finding.problem for finding in server.check(settings)] == [None, None, None]
    assert settings.server
    wrong = replace(
        settings.server,
        database=replace(settings.server.database, password="wrong"),
        bucket=replace(settings.server.bucket, name="no-such-bucket"),
    )
    [database, storage, folder] = server.check(replace(settings, server=wrong))
    assert "password authentication failed" in str(database.problem)
    assert "it has no bucket" in str(storage.problem)
    assert folder.problem is None


# --- The settings --------------------------------------------------------------------------------------------------


def environment(folder: Path, **more: str) -> dict[str, str]:
    folder.mkdir(exist_ok=True)
    (folder / "token").write_text(TOKEN + "\n")
    (folder / "database-password").write_text("p@ss/wörd")
    return {
        "NX_SECRETS_DIR": str(folder),
        "NX_INSTALLATION": "team-ai/nx",
        "NX_DATABASE_HOST": "db.example.com",
        "NX_STORAGE_BUCKET": "nx-files",
        **more,
    }


def test_the_settings_come_from_variables_and_files(tmp_path: Path) -> None:
    settings = server_settings.read(environment(tmp_path / "s", NX_DATABASE_PORT="6432"))
    assert settings.token == TOKEN
    assert settings.server
    assert settings.server.database == DatabaseServer(
        host="db.example.com", port=6432, name="nx", user="nx", password="p@ss/wörd"
    )
    assert settings.server.bucket.prefix == "team-ai/nx"
    assert settings.server.bucket.access_key is None
    assert "p@ss" not in repr(settings) and TOKEN not in repr(settings)
    known_to_jobs = settings.for_jobs()
    assert known_to_jobs.token == "" and known_to_jobs.server
    assert known_to_jobs.server.database.password == ""


def test_everything_that_is_missing_is_named_at_once(tmp_path: Path) -> None:
    with pytest.raises(SettingsMissingError) as error:
        server_settings.read({"NX_SECRETS_DIR": str(tmp_path), "NX_PORT": "http"})
    for name in (
        *("`token`", "`database-password`", "NX_DATABASE_HOST", "NX_STORAGE_BUCKET"),
        *("NX_INSTALLATION", "NX_PORT"),
    ):
        assert name in error.value.detail
    given = environment(tmp_path / "s", NX_DATABASE_TLS="maybe", NX_STORAGE_ENDPOINT="files:9000")
    (tmp_path / "s" / "storage-access-key").write_text("only one")
    (tmp_path / "s" / "token").write_text("short")
    with pytest.raises(SettingsMissingError) as error:
        server_settings.read(given)
    for name in ("NX_DATABASE_TLS", "NX_STORAGE_ENDPOINT", "`storage-secret-key`", "32 characters"):
        assert name in error.value.detail


# --- As a program ---------------------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="not run: a server runs on Linux only")
def test_the_program_migrates_starts_and_stops_on_a_signal(
    settings: Settings, tmp_path: Path
) -> None:
    given = settings.server
    assert given
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    env = {
        **os.environ,
        **environment(
            tmp_path / "secrets",
            NX_INSTALLATION=given.installation,
            NX_DATABASE_HOST=given.database.host,
            NX_DATABASE_PORT=str(given.database.port),
            NX_DATABASE_NAME=given.database.name,
            NX_DATABASE_USER=given.database.user,
            NX_DATABASE_TLS="off",
            NX_STORAGE_BUCKET=given.bucket.name,
            NX_STORAGE_ENDPOINT=str(given.bucket.endpoint),
            NX_DATA_DIR=str(tmp_path / "data"),
            NX_PORT=str(port),
        ),
    }
    for name, content in (
        ("database-password", given.database.password),
        ("storage-access-key", "made-up"),
        ("storage-secret-key", "made-up"),
    ):
        (tmp_path / "secrets" / name).write_text(content)
    command = [sys.executable, "-I", "-m", "nx_engine", "--mode", "server"]

    def run(*more: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*command, *more], env=env, capture_output=True, text=True)

    looked = run("--check")
    assert (looked.returncode, looked.stdout.count(": yes")) == (0, 3), looked.stdout
    migrated = run("--migrate")
    assert migrated.returncode == 0, migrated.stderr
    with subprocess.Popen(command, env=env, stderr=subprocess.PIPE, text=True) as engine:
        address = f"http://127.0.0.1:{port}"

        def answer(path: str) -> Any:
            with contextlib.suppress(httpx.TransportError):
                return httpx.get(f"{address}{path}", headers=SIGNED_IN, trust_env=False)

        until(lambda: (found := answer("/health/ready")) and found.status_code == 200)
        assert answer("/api/v1/core/status").json()["workspace"]["name"] == "Team server"
        engine.terminate()
        assert engine.wait(30) in (0, -15)
        assert engine.stderr
        written = engine.stderr.read()
    assert TOKEN not in written and given.database.password + "@" not in written


def test_a_pod_borrows_its_keys_for_the_storage(
    settings: Settings, storage_port: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As on Amazon EKS: the cloud puts a token in a file, and the pod exchanges it for keys."""
    token = tmp_path / "token"
    token.write_text("made-up", encoding="utf-8")
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.setenv("AWS_WEB_IDENTITY_TOKEN_FILE", str(token))
    monkeypatch.setenv("AWS_ROLE_ARN", "arn:aws:iam::123456789012:role/made-up")
    monkeypatch.setenv("AWS_ENDPOINT_URL_STS", f"http://localhost:{storage_port}")
    declared: list[str] = []

    @contextmanager
    def permit(host: str) -> Iterator[None]:
        declared.append(host)
        yield

    outside.use_permit(permit)
    try:
        assert settings.server
        bucket = replace(settings.server.bucket, access_key=None, secret_key=None)
        store = server.storage_of(replace(settings.server, bucket=bucket))
        assert isinstance(store, ObjectStore)
        store.try_out()
        # Once for the keys, and then only the storage.
        assert declared[0] == "localhost"
        assert set(declared[1:]) == {"127.0.0.1"}

        keys = store._client._session.get_credentials()
        first = keys.access_key
        keys._expiry_time -= timedelta(hours=1)
        store.check()
        assert declared.count("localhost") == 2
        assert keys.access_key != first
    finally:
        outside.use_permit(None)


def test_without_keys_the_storage_says_so(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nowhere")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nowhere")
    assert settings.server
    bucket = replace(settings.server.bucket, access_key=None, secret_key=None)
    with pytest.raises(StorageUnreachableError, match="no keys are set"):
        server.storage_of(replace(settings.server, bucket=bucket)).check()

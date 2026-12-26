"""The encrypted workspace in the running engine, and the way back in without the key."""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import EncryptionMissingError, FileDamagedError, SecretStoreState
from nx_engine.core import artifacts, db, host, workspace
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.modules.security import service
from nx_engine.modules.security.encryption import database
from nx_engine.modules.security.encryption.workspace import KEY_FILE, WorkspaceKeeper
from nx_engine.modules.security.models import SettingRow
from nx_engine.modules.security.secret_store.for_tests import MemoryStore
from nx_engine.testing import BASE_URL

MARKER = "marker-90be-do-not-find-me"
KEY = "/api/v1/security/workspace-key"

Engine = Callable[[], TestClient]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    """The secret store of "this computer", which outlives a start of the engine."""
    store = MemoryStore()
    monkeypatch.setattr(service, "choose_store", lambda: store)
    return store


@pytest.fixture
def engine(settings: Settings, store: MemoryStore) -> Iterator[Engine]:
    """Starts the engine. A second call stops the first engine and starts a new one."""
    if settings.database_url:
        pytest.skip("The app encrypts SQLite only. On PostgreSQL the provider does")
    running: list[TestClient] = []

    def stop() -> None:
        while running:
            running.pop().__exit__(None, None, None)
        service._known_keys.clear()  # a new process does not know them

    def start() -> TestClient:
        stop()
        headers = {"Authorization": f"Bearer {settings.token}"}
        client = TestClient(
            create_app(settings), BASE_URL, headers=headers, raise_server_exceptions=False
        )
        running.append(client)
        return client.__enter__()

    yield start
    stop()


def get(client: TestClient, path: str = KEY) -> dict[str, Any]:
    answer = client.get(path)
    assert answer.status_code == 200, answer.text
    data: dict[str, Any] = answer.json()
    return data


def post(client: TestClient, path: str, body: object = None, status: int = 200) -> dict[str, Any]:
    answer = client.post(f"{KEY}{path}", json=body)
    assert answer.status_code == status, answer.text
    data: dict[str, Any] = answer.json()
    return data


def save_recovery_key(client: TestClient) -> str:
    key: str = post(client, "/recovery-key")["recovery_key"]
    post(client, "/recovery-key/confirm", {"last_group": key[-4:]})
    return key


def write_marker() -> None:
    with db.session() as session:
        session.add(SettingRow(name="marker", value=MARKER))


def read_marker() -> str | None:
    with db.read_session() as session:
        row = session.get(SettingRow, "marker")
        return row.value if row else None


def actions(client: TestClient) -> list[str]:
    return [entry["action"] for entry in get(client, "/api/v1/security/activity")["items"]]


def files_with(word: str, folder: Path) -> list[str]:
    return [
        str(path)
        for path in folder.rglob("*")
        # Windows lets nobody read `workspace.lock` while the app runs. It holds one byte.
        if path.is_file() and path.suffix != ".lock" and word.encode() in path.read_bytes()
    ]


def test_nothing_in_the_data_folder_shows_the_content(engine: Engine, settings: Settings) -> None:
    client = engine()
    write_marker()
    digest = artifacts.put(io.BytesIO(MARKER.encode() * 100_000), "documents")
    assert get(client)["is_open"]
    folder = host.workspace().folder
    workspace.back_up(host.workspace(), service.unlock_database(folder), reason="daily")
    assert len(list(host.workspace().backups.glob("*.db"))) == 1
    assert files_with(MARKER, settings.data_dir) == []
    engine()
    assert read_marker() == MARKER
    with artifacts.open(digest) as file:
        file.seek(len(MARKER) * 70_000)
        assert file.read(len(MARKER)) == MARKER.encode()
    assert files_with(MARKER, settings.data_dir) == []


def test_a_changed_or_swapped_file_is_found(engine: Engine) -> None:
    engine()
    first = artifacts.put(io.BytesIO(b"one" * 1000), "documents")
    second = artifacts.put(io.BytesIO(b"two" * 1000), "documents")
    third = artifacts.put(io.BytesIO(b"new" * 200_000), "documents")
    store = artifacts.FolderStore(host.workspace().artifacts)
    store.path(first).write_bytes(store.path(second).read_bytes())
    with pytest.raises(FileDamagedError):
        artifacts.open(first)
    content = bytearray(store.path(third).read_bytes())
    content[1000] ^= 1
    store.path(third).write_bytes(content)
    with pytest.raises(FileDamagedError), artifacts.open(third) as file:
        file.read()
    for digest, state in ((first, "changed"), (second, "ok"), (third, "changed")):
        assert artifacts.check(digest) == state


def test_the_way_to_another_computer(
    engine: Engine, store: MemoryStore, settings: Settings
) -> None:
    client = engine()
    write_marker()
    assert get(client) == {
        "is_open": True,
        "lock": None,
        "detail": None,
        "next_step": None,
        "store": store.name,
        "key_is_saved": True,
        "recovery_key_made_at": None,
    }
    key = save_recovery_key(client)
    assert get(client)["recovery_key_made_at"] is not None
    assert "security.recovery_key_made" in actions(client)

    store.items.clear()  # another computer: the folder is there, the key is not
    client = engine()
    status = get(client, "/api/v1/core/status")
    assert status["workspace"] is None
    assert status["workspace_problem"]["code"] == "security.workspace_locked"
    locked = get(client)
    assert (locked["is_open"], locked["lock"]) == (False, "needs_recovery_key")
    assert client.get("/api/v1/security/activity").status_code == 503

    refused = post(client, "/recover", {"recovery_key": "WRONG"}, status=400)
    assert refused["code"] == "security.wrong_recovery_key"
    opened = post(client, "/recover", {"recovery_key": key.lower()})
    assert (opened["is_open"], opened["key_is_saved"]) == (True, True)
    assert read_marker() == MARKER
    assert "security.workspace_recovered" in actions(client)
    assert get(client, "/api/v1/core/status")["workspace_problem"] is None
    assert files_with(key, settings.data_dir) == []

    engine()
    assert read_marker() == MARKER


def test_a_backup_brings_a_recovery_key_of_its_own(
    engine: Engine, store: MemoryStore, settings: Settings
) -> None:
    client = engine()
    write_marker()
    key = save_recovery_key(client)
    file = host.workspace().folder / "workspace-key.json"
    before = file.read_text("utf-8")
    first, second = (service.for_workspace().key_for_backup() for _ in range(2))
    assert first.recovery_key.reveal() != second.recovery_key.reveal() != key
    assert file.read_text("utf-8") == before
    assert json.loads(first.own_key_file) == json.loads(before)
    assert first.recovery_key.reveal() not in first.key_file

    store.items.clear()  # another computer, where the backup was restored
    file.write_text(first.key_file, "utf-8")
    client = engine()
    post(client, "/recover", {"recovery_key": second.recovery_key.reveal()}, status=400)
    post(client, "/recover", {"recovery_key": key}, status=400)
    post(client, "/recover", {"recovery_key": first.recovery_key.reveal()})
    assert read_marker() == MARKER

    file.write_text(first.own_key_file, "utf-8")
    store.items.clear()
    client = engine()
    post(client, "/recover", {"recovery_key": key})
    assert read_marker() == MARKER


def test_a_computer_without_a_secret_store(engine: Engine, store: MemoryStore) -> None:
    store.state = SecretStoreState.UNAVAILABLE
    client = engine()
    assert get(client)["lock"] == "no_store"
    key = save_recovery_key(client)
    opened = get(client)
    assert (opened["is_open"], opened["key_is_saved"]) == (True, False)
    write_marker()
    assert "security.recovery_key_made" in actions(client)

    client = engine()
    assert get(client)["lock"] == "needs_recovery_key"
    post(client, "/recover", {"recovery_key": key})
    assert read_marker() == MARKER


def test_a_locked_secret_store(engine: Engine, store: MemoryStore) -> None:
    engine()
    write_marker()
    store.state = SecretStoreState.LOCKED
    client = engine()
    assert get(client)["lock"] == "store_locked"
    assert post(client, "/unlock-store")["is_open"]
    assert read_marker() == MARKER


def test_a_damaged_database_goes_back_to_an_encrypted_copy(
    engine: Engine, settings: Settings
) -> None:
    engine()
    write_marker()
    info = host.workspace()
    workspace.back_up(info, service.unlock_database(info.folder), reason="daily")
    client = engine()
    client.__exit__(None, None, None)
    info.database.write_bytes(b"damaged" * 10_000)
    client = engine()
    problem = get(client, "/api/v1/core/status")["workspace_problem"]
    assert problem["code"] == "core.workspace_damaged"
    answer = client.post(f"/api/v1/core/workspaces/{info.id}/restore")
    assert answer.status_code == 200, answer.text
    assert read_marker() == MARKER
    assert files_with(MARKER, settings.data_dir) == []


def test_moving_an_encrypted_workspace(engine: Engine, store: MemoryStore, tmp_path: Path) -> None:
    store.state = SecretStoreState.UNAVAILABLE
    client = engine()
    save_recovery_key(client)
    write_marker()
    target = tmp_path / "moved here"
    path = f"/api/v1/core/workspaces/{host.workspace().id}/move"
    answer = client.post(path, json={"folder": str(target)})
    assert answer.status_code == 200, answer.text
    assert host.workspace().folder == target
    assert read_marker() == MARKER
    assert (target / KEY_FILE).exists()


def test_a_workspace_of_an_early_version_is_encrypted_at_the_first_start(
    engine: Engine, store: MemoryStore, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as early:
        early.delattr(service, "unlock_database")
        engine()
        write_marker()
        digest = artifacts.put(io.BytesIO(MARKER.encode() * 3), "documents")
        artifacts.use(digest, "security.test", "1", label="x")
        folder = host.workspace().folder
        client = engine()
        client.__exit__(None, None, None)
    with closing(sqlite3.connect(folder / "workspace.db")) as plain:
        assert plain.execute("SELECT count(*) FROM security_settings").fetchone()[0] >= 1
    assert files_with(MARKER, settings.data_dir) != []
    client = engine()
    assert read_marker() == MARKER
    assert files_with(MARKER, settings.data_dir) == []
    assert "security.workspace_encrypted" in actions(client)
    with artifacts.open(digest) as file:
        assert file.read() == MARKER.encode() * 3
    engine()
    artifacts.verify(digest)


def test_without_the_library_the_engine_opens_nothing(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine()
    folder = host.workspace().folder

    def missing() -> Any:
        raise EncryptionMissingError("The library is missing.")

    monkeypatch.setattr(database, "driver", missing)
    client = engine()
    status = get(client, "/api/v1/core/status")
    assert status["workspace_problem"]["code"] == "security.encryption_missing"
    assert database.look_at(folder / "workspace.db")[0] is database.Kind.ENCRYPTED


def test_the_key_is_gone_from_memory_after_closing(engine: Engine) -> None:
    client = engine()
    assert isinstance(service.keeper(), WorkspaceKeeper)
    client.__exit__(None, None, None)
    assert service._keeper is None


def test_a_copied_folder_does_not_open_elsewhere(
    engine: Engine, store: MemoryStore, tmp_path: Path
) -> None:
    client = engine()
    write_marker()
    folder = host.workspace().folder
    stolen = tmp_path / "stolen"
    shutil.copytree(folder, stolen)
    engine()
    store.items.clear()
    service._known_keys.clear()
    client = engine()
    answer = client.post("/api/v1/core/workspaces/open-folder", json={"folder": str(stolen)})
    assert answer.status_code == 503
    assert answer.json()["code"] == "security.workspace_locked"
    assert get(client)["lock"] == "key_lost"

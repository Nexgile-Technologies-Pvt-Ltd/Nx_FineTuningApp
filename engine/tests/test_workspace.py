"""Workspaces on disk: opening, upgrades, damage, copies and moving."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.core import db, disks, host, workspace
from nx_engine.core.api import create_app
from nx_engine.core.modules import ModuleInfo, all_modules
from nx_engine.core.settings import Settings
from nx_engine.core.types import utc_now
from nx_engine.testing import BASE_URL, only_on_sqlite

HELLO = next(module for module in all_modules() if module.name == "hello")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A closed workspace with one row in it."""
    place = tmp_path / "Mein Ordner äöü" / "w"
    workspace.create(place, "Tést 1")
    opened = workspace.open_workspace(place, [HELLO])
    add(opened.database, "first")
    opened.close()
    return place


def add(database: db.Database, name: str) -> None:
    with database.session() as session:
        session.execute(
            sa.text(
                "INSERT INTO hello_greetings (id, name, message, created_at) "
                "VALUES (:name, :name, '', '2026-01-01 00:00:00')"
            ),
            {"name": name},
        )


def names(place: Path) -> list[str]:
    with closing(sqlite3.connect(place / "workspace.db")) as connection:
        return [row[0] for row in connection.execute("SELECT name FROM hello_greetings ORDER BY 1")]


def digest(file: Path) -> str:
    return hashlib.sha256(file.read_bytes()).hexdigest()


def module_with(tmp_path: Path, *steps: str) -> ModuleInfo:
    """`hello` as a later version of the app has it: with more migrations."""
    versions = tmp_path / "later" / "migrations"
    shutil.copytree(HELLO.migrations, versions, ignore=shutil.ignore_patterns("__pycache__"))
    before = "hello_0001"
    for number, step in enumerate(steps, 2):
        name = f"hello_{number:04d}"
        (versions / f"{name}_step.py").write_text(
            f"import sqlalchemy as sa\nfrom alembic import op\n"
            f"revision = {name!r}\ndown_revision = {before!r}\nbranch_labels = None\ndepends_on = None\n"
            f"def upgrade():\n    {step}\n"
        )
        before = name
    return replace(HELLO, path=versions.parent)


@pytest.fixture
def later(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Plays a later version of the app, in which `hello` has more migrations."""

    def use(*steps: str) -> ModuleInfo:
        module = module_with(tmp_path, *steps)
        others = [info for info in all_modules() if info.name != "hello"]
        monkeypatch.setattr(db, "all_modules", lambda: [*others, module])
        return module

    return use


# --- Upgrades ---


def test_an_upgrade_makes_a_copy_first(folder: Path, later) -> None:
    module = later("op.add_column('hello_greetings', sa.Column('colour', sa.Text()))")
    opened = workspace.open_workspace(folder, [module])
    [copy] = workspace.list_backups(opened.info)
    opened.close()
    assert copy.reason == "upgrade"
    assert names(folder) == ["first"]
    with closing(sqlite3.connect(copy.file)) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(hello_greetings)")]
    assert "colour" not in columns
    workspace.open_workspace(folder, [module]).close()
    assert len(workspace.list_backups(opened.info)) == 1  # nothing to upgrade, so no new copy


def test_a_failed_upgrade_goes_back_to_how_it_was(folder: Path, later) -> None:
    before = names(folder)
    module = later(
        'op.execute("DELETE FROM hello_greetings")',
        "raise RuntimeError('broken')",
    )
    with pytest.raises(workspace.UpgradeFailedError) as error:
        workspace.open_workspace(folder, [module])
    assert "back as it was" in error.value.detail
    assert names(folder) == before
    # The version of the app from before opens it again.
    opened = workspace.open_workspace(folder, [HELLO])
    add(opened.database, "second")
    opened.close()


def test_no_upgrade_starts_when_the_copy_does_not_fit(
    folder: Path, later, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = later('op.execute("DELETE FROM hello_greetings")')
    monkeypatch.setattr(disks, "free_bytes", lambda _folder: 1000)
    with pytest.raises(disks.DiskFullError):
        workspace.open_workspace(folder, [module])
    assert names(folder) == ["first"]
    assert list((folder / "backups").iterdir()) == []


@pytest.mark.parametrize("table", ["alembic_version_hello", "alembic_version_not_there_yet"])
def test_a_workspace_of_a_newer_app_is_not_changed(folder: Path, table: str) -> None:
    with closing(sqlite3.connect(folder / "workspace.db")) as connection:
        connection.execute(f"CREATE TABLE IF NOT EXISTS {table} (version_num TEXT)")
        connection.execute(f"DELETE FROM {table}")
        connection.execute(f"INSERT INTO {table} VALUES ('hello_9999')")
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = digest(folder / "workspace.db")
    with pytest.raises(db.WorkspaceTooNewError) as error:
        workspace.open_workspace(folder, [HELLO])
    assert "newer version" in error.value.detail
    assert digest(folder / "workspace.db") == before


def test_a_folder_layout_of_a_newer_app_is_refused(folder: Path) -> None:
    info = json.loads((folder / "workspace.json").read_text(encoding="utf-8"))
    (folder / "workspace.json").write_text(json.dumps({**info, "format": 99}))
    with pytest.raises(db.WorkspaceTooNewError):
        workspace.open_workspace(folder, [HELLO])


def test_two_modules_have_their_own_migration_files() -> None:
    folders = {module.migrations for module in all_modules()}
    assert len(folders) == len(all_modules())


# --- Damage and copies ---


def break_file(file: Path) -> None:
    content = bytearray(file.read_bytes())
    content[4096:] = b"\xff" * (len(content) - 4096)
    file.write_bytes(content)


def test_a_damaged_database_goes_back_to_the_latest_good_copy(folder: Path) -> None:
    info = workspace.read(folder)
    good = workspace.back_up(info, reason="daily")
    bad = workspace.back_up(info, reason="daily")
    break_file(bad.file)
    break_file(folder / "workspace.db")
    damaged = digest(folder / "workspace.db")
    with pytest.raises(db.WorkspaceDamagedError):
        workspace.open_workspace(folder, [HELLO])
    assert workspace.restore(info).file == good.file
    workspace.open_workspace(folder, [HELLO]).close()
    assert names(folder) == ["first"]
    [kept] = (folder / "damaged").glob("*/workspace.db")
    assert digest(kept) == damaged


def test_after_the_way_back_to_an_older_app_its_own_copy_is_used(folder: Path) -> None:
    """The newer app made its daily copy after it had changed the tables."""
    info = workspace.read(folder)
    own = workspace.back_up(info, reason="upgrade")
    with closing(sqlite3.connect(folder / "workspace.db")) as connection:
        connection.execute("UPDATE alembic_version_hello SET version_num = 'hello_9999'")
        connection.commit()
    newer = workspace.back_up(info, reason="daily")
    before = digest(newer.file)
    with pytest.raises(db.WorkspaceTooNewError):
        workspace.open_workspace(folder, [HELLO])
    assert workspace.restore(info).file == own.file
    workspace.open_workspace(folder, [HELLO]).close()
    assert names(folder) == ["first"]
    assert digest(newer.file) == before
    assert not list((folder / "backups").glob("*-wal"))


def test_a_missing_database_is_never_replaced_by_an_empty_one(folder: Path) -> None:
    (folder / "workspace.db").unlink()
    with pytest.raises(db.WorkspaceDamagedError, match="missing"):
        workspace.open_workspace(folder, [HELLO])
    assert not (folder / "workspace.db").exists()
    with pytest.raises(workspace.NoBackupError):
        workspace.restore(workspace.read(folder))


def test_after_a_crash_the_whole_database_is_checked(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks: list[bool] = []

    def check(_file: Path, _sqlite: object, *, thorough: bool = False) -> None:
        checks.append(thorough)

    monkeypatch.setattr(workspace, "check", check)
    workspace.open_workspace(folder, [HELLO]).close()
    (folder / "workspace.open").touch()
    workspace.open_workspace(folder, [HELLO]).close()
    workspace.open_workspace(folder, [HELLO]).close()
    assert checks == [False, True, False]


def test_only_the_newest_copies_and_the_last_one_before_an_upgrade_stay(folder: Path) -> None:
    info = workspace.read(folder)
    first = workspace.back_up(info, reason="upgrade")
    last = workspace.back_up(info, reason="upgrade")
    for _ in range(workspace.KEEP_BACKUPS + 2):
        newest = workspace.back_up(info, reason="daily")
    kept = [backup.file for backup in workspace.list_backups(info)]
    assert len(kept) == workspace.KEEP_BACKUPS + 1
    assert newest.file in kept
    assert last.file in kept
    assert first.file not in kept


def test_the_daily_copy_is_made_once_a_day(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = workspace.read(folder)
    workspace.back_up_if_due(info)
    assert workspace.list_backups(info) == []
    now = utc_now()
    monkeypatch.setattr(workspace, "utc_now", lambda: now + timedelta(days=1, minutes=1))
    workspace.back_up_if_due(info)
    workspace.back_up_if_due(info)
    assert len(workspace.list_backups(info)) == 1


def test_a_copy_can_be_made_while_the_workspace_is_in_use(folder: Path) -> None:
    opened = workspace.open_workspace(folder, [HELLO])
    with opened.database.read_session() as reader:
        reader.execute(sa.text("SELECT * FROM hello_greetings")).all()
        add(opened.database, "second")
        copy = workspace.back_up(opened.info, reason="daily")
    opened.close()
    with closing(sqlite3.connect(copy.file)) as connection:
        assert connection.execute("SELECT count(*) FROM hello_greetings").fetchone() == (2,)


# --- One engine at a time ---


def test_a_second_engine_is_refused(folder: Path) -> None:
    code = (
        "import sys; from pathlib import Path; from nx_engine.core import workspace\n"
        "try:\n    workspace.open_workspace(Path(sys.argv[1]), [])\n"
        "except workspace.WorkspaceInUseError as error:\n    print(error.code)\n"
    )
    opened = workspace.open_workspace(folder, [HELLO])
    with pytest.raises(workspace.WorkspaceInUseError):
        workspace.open_workspace(folder, [HELLO])
    second = subprocess.run(
        [sys.executable, "-c", code, str(folder)], capture_output=True, text=True, check=True
    )
    assert second.stdout.strip() == "core.workspace_in_use"
    opened.close()
    workspace.open_workspace(folder, [HELLO]).close()


# --- Places ---


@pytest.mark.parametrize(
    "place",
    [
        "/home/ada/OneDrive - Example GmbH/Data",
        "/Users/ada/Library/CloudStorage/GoogleDrive-ada@example.com/My Drive/w",
        "/Users/ada/Library/Mobile Documents/com~apple~CloudDocs/w",
        "/home/ada/Dropbox/w",
        "/home/ada/Nextcloud/w",
    ],
)
def test_a_synced_folder_is_recognised(place: str) -> None:
    assert disks.synced_part(Path(place))


@pytest.mark.parametrize("place", ["/home/ada/boxes/w", "/data/one drive/w", "/home/ada/.local/w"])
def test_a_normal_folder_is_fine(place: str) -> None:
    assert disks.synced_part(Path(place)) is None


def test_a_synced_folder_with_its_own_name_is_found_through_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "Company files"))
    assert disks.synced_part(tmp_path / "Company files" / "w") == "Company files"


@pytest.mark.parametrize("kind", ["nfs4", "cifs", "smbfs", "9p", "fuse.sshfs", "afpfs"])
def test_a_workspace_on_a_network_drive_does_not_open_and_can_be_moved(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    if sys.platform == "win32":
        monkeypatch.setattr(
            disks, "_on_network", lambda place: place.is_relative_to(folder.resolve())
        )
    else:
        monkeypatch.setattr(
            disks,
            "file_system",
            lambda place: kind if place.is_relative_to(folder.resolve()) else "ext4",
        )
    with pytest.raises(disks.UnsafeFolderError, match="network drive") as error:
        workspace.open_workspace(folder, [HELLO])
    assert "Move the workspace" in error.value.next_step
    moved = workspace.move(workspace.read(folder), tmp_path / "here")
    workspace.open_workspace(moved.folder, [HELLO]).close()
    assert names(moved.folder) == ["first"]


def test_the_file_system_of_this_folder_is_known(tmp_path: Path) -> None:
    assert disks.file_system(tmp_path)
    assert disks.why_unsafe(tmp_path) is None


def test_moving_keeps_every_file_and_the_old_folder(folder: Path, tmp_path: Path) -> None:
    (folder / "artifacts" / "ab").mkdir()
    (folder / "artifacts" / "ab" / "file").write_bytes(os.urandom(5000))
    before = digest(folder / "artifacts" / "ab" / "file")
    moved = workspace.move(workspace.read(folder), tmp_path / "new place" / "w")
    assert digest(moved.folder / "artifacts" / "ab" / "file") == before
    assert names(moved.folder) == ["first"]
    assert not folder.exists()
    [old] = folder.parent.iterdir()
    assert digest(old / "artifacts" / "ab" / "file") == before
    with pytest.raises(workspace.WorkspaceNotFoundError):
        workspace.read(old)


def test_a_move_without_enough_space_changes_nothing(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disks, "free_bytes", lambda _folder: 1000)
    with pytest.raises(disks.DiskFullError):
        workspace.move(workspace.read(folder), tmp_path / "other")
    assert names(folder) == ["first"]
    assert not (tmp_path / "other").exists()


def test_a_file_that_antivirus_holds_for_a_moment_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "new").write_text("new")
    real, attempts = os.replace, []

    def held(source: Path, target: Path) -> None:
        attempts.append(source)
        if len(attempts) < 4:
            error = PermissionError(13, "The process cannot access the file")
            error.winerror = 32  # type: ignore[attr-defined]
            raise error
        real(source, target)

    monkeypatch.setattr(os, "replace", held)
    disks.replace(tmp_path / "new", tmp_path / "old")
    assert (tmp_path / "old").read_text() == "new"
    assert len(attempts) == 4


HOLD = """
import ctypes, sys, time
open_file = ctypes.windll.kernel32.CreateFileW
open_file.restype = ctypes.c_void_p
read, for_itself_alone, that_exists = 0x80000000, 0, 3
handle = open_file(sys.argv[1], read, for_itself_alone, None, that_exists, 0, None)
assert handle != ctypes.c_void_p(-1).value, ctypes.GetLastError()
print("held", flush=True)
time.sleep(0.8)
"""
"""What antivirus software does with a new file: it opens it so that nobody else can, and lets go a moment later."""


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows lets a program lock out others")
@pytest.mark.parametrize("what", ["open the database", "replace a file", "delete a file"])
def test_a_file_that_another_program_really_holds_is_tried_again(
    folder: Path, tmp_path: Path, what: str
) -> None:
    (tmp_path / "new").write_text("new")
    (tmp_path / "old").write_text("old")
    held = folder / "workspace.db" if what == "open the database" else tmp_path / "old"
    with subprocess.Popen(
        [sys.executable, "-c", HOLD, str(held)], stdout=subprocess.PIPE, text=True
    ) as other:
        assert other.stdout and other.stdout.readline().strip() == "held"
        with pytest.raises(PermissionError):
            held.open("rb")
        if what == "open the database":
            assert names(folder) == ["first"]
        elif what == "replace a file":
            disks.replace(tmp_path / "new", tmp_path / "old")
            assert (tmp_path / "old").read_text() == "new"
        else:
            disks.remove(tmp_path / "old")
            assert not (tmp_path / "old").exists()
    assert other.returncode == 0


# --- The engine ---


@pytest.fixture
def start(settings: Settings) -> Iterator[Callable[..., TestClient]]:
    opened: list[TestClient] = []

    def run(changed: Settings = settings) -> TestClient:
        client = TestClient(
            create_app(changed), BASE_URL, headers={"Authorization": f"Bearer {settings.token}"}
        )
        opened.append(client.__enter__())
        return client

    yield run
    for client in opened:
        client.__exit__(None, None, None)


def stop(client: TestClient) -> None:
    client.__exit__(None, None, None)


def test_the_first_start_makes_a_workspace_and_the_next_one_opens_it(start) -> None:
    client = start()
    client.post("/api/v1/hello/greetings", json={"name": "Ada"})
    first = client.get("/api/v1/core/workspaces").json()
    stop(client)
    client = start()
    assert client.get("/api/v1/core/workspaces").json() == first
    assert first[0]["name"] == "My workspace"
    assert first[0]["is_open"]
    assert len(client.get("/api/v1/hello/greetings").json()["items"]) == 1


@only_on_sqlite
def test_workspaces_are_separate_and_can_be_switched(client: TestClient) -> None:
    [first] = client.get("/api/v1/core/workspaces").json()
    client.post("/api/v1/hello/greetings", json={"name": "Ada"})
    second = client.post("/api/v1/core/workspaces", json={"name": " Zweite "}).json()
    assert second["name"] == "Zweite"
    assert client.get("/api/v1/hello/greetings").json()["items"] == []
    client.patch(f"/api/v1/core/workspaces/{first['id']}", json={"name": "Erste"})
    client.post(f"/api/v1/core/workspaces/{first['id']}/open")
    assert len(client.get("/api/v1/hello/greetings").json()["items"]) == 1
    listed = client.get("/api/v1/core/workspaces").json()
    assert [(item["name"], item["is_open"]) for item in listed] == [
        ("Erste", True),
        ("Zweite", False),
    ]


@only_on_sqlite
def test_a_damaged_workspace_is_explained_and_the_app_can_restore_it(start, settings) -> None:
    client = start()
    client.post("/api/v1/hello/greetings", json={"name": "Ada"})
    here = host.workspace()
    workspace.back_up(here, host.current()._unlock(here.folder), reason="daily")
    stop(client)
    break_file(here.database)
    client = start()
    status = client.get("/api/v1/core/status").json()
    assert status["workspace"] is None
    assert status["workspace_problem"]["code"] == "core.workspace_damaged"
    answer = client.get("/api/v1/hello/greetings")
    assert answer.json()["code"] == "core.workspace_damaged"
    restored = client.post(f"/api/v1/core/workspaces/{here.id}/restore")
    assert restored.json()["reason"] == "daily"
    assert client.get("/api/v1/core/status").json()["workspace_problem"] is None
    assert len(client.get("/api/v1/hello/greetings").json()["items"]) == 1


def test_on_a_new_computer_the_app_can_ask_for_the_first_workspace(
    start, settings, tmp_path
) -> None:
    client = start(replace(settings, first_workspace="ask"))
    status = client.get("/api/v1/core/status").json()
    assert status["workspace"] is None
    assert status["workspace_problem"]["code"] == "core.no_workspace"
    assert client.get("/api/v1/core/workspaces").json() == []
    assert client.get("/api/v1/hello/greetings").json()["code"] == "core.no_workspace"
    # A folder that does not work is refused, and the app still asks.
    (tmp_path / "used").mkdir()
    (tmp_path / "used" / "letter.txt").write_text("mine")
    used = {"name": "Claims", "folder": str(tmp_path / "used")}
    assert client.post("/api/v1/core/workspaces", json=used).status_code >= 400
    status = client.get("/api/v1/core/status").json()
    assert status["workspace_problem"]["code"] == "core.no_workspace"
    made = client.post("/api/v1/core/workspaces", json={"name": "Claims"})
    assert made.status_code == 201
    status = client.get("/api/v1/core/status").json()
    assert (status["workspace"]["name"], status["workspace_problem"]) == ("Claims", None)
    stop(client)
    # The next start opens it without a question.
    client = start(replace(settings, first_workspace="ask"))
    assert client.get("/api/v1/core/status").json()["workspace"]["name"] == "Claims"


def test_an_open_workspace_can_be_moved(client: TestClient, tmp_path: Path) -> None:
    [first] = client.get("/api/v1/core/workspaces").json()
    client.post("/api/v1/hello/greetings", json={"name": "Ada"})
    target = tmp_path / "somewhere else"
    moved = client.post(
        f"/api/v1/core/workspaces/{first['id']}/move", json={"folder": str(target)}
    ).json()
    assert moved["folder"] == str(target)
    assert moved["id"] == first["id"]
    assert len(client.get("/api/v1/hello/greetings").json()["items"]) == 1
    assert [item["folder"] for item in client.get("/api/v1/core/workspaces").json()] == [
        str(target)
    ]


def test_a_folder_moved_by_hand_is_shown_as_missing_and_can_be_found_again(
    client: TestClient, tmp_path: Path
) -> None:
    [first] = client.get("/api/v1/core/workspaces").json()
    client.post("/api/v1/core/workspaces", json={"name": "Other"})
    shutil.move(first["folder"], tmp_path / "moved by hand")
    gone = client.get("/api/v1/core/workspaces").json()[1]
    assert (gone["folder"], gone["name"]) == (first["folder"], None)
    opened = client.post(
        "/api/v1/core/workspaces/open-folder", json={"folder": str(tmp_path / "moved by hand")}
    )
    assert opened.json()["id"] == first["id"]
    client.post("/api/v1/core/workspaces/forget-folder", json={"folder": first["folder"]})
    assert len(client.get("/api/v1/core/workspaces").json()) == 2


def test_a_wrong_folder_leaves_the_open_workspace_alone(client: TestClient, tmp_path: Path) -> None:
    before = client.get("/api/v1/core/status").json()["workspace"]
    (tmp_path / "wrong").mkdir()
    wrong = {"folder": str(tmp_path / "wrong")}
    assert client.post("/api/v1/core/workspaces/open-folder", json=wrong).status_code >= 400
    assert client.get("/api/v1/core/status").json()["workspace"] == before
    assert len(client.get("/api/v1/core/workspaces").json()) == 1


def test_a_workspace_can_be_closed_and_opened_again(client: TestClient) -> None:
    client.post("/api/v1/hello/greetings", json={"name": "Ada"})
    assert client.post("/api/v1/core/workspaces/close").status_code == 204
    status = client.get("/api/v1/core/status").json()
    assert (status["workspace"], status["workspace_problem"]["code"]) == (None, "core.no_workspace")
    assert client.get("/api/v1/hello/greetings").json()["code"] == "core.no_workspace"
    [known] = client.get("/api/v1/core/workspaces").json()
    opened = client.post("/api/v1/core/workspaces/open-folder", json={"folder": known["folder"]})
    assert opened.status_code == 200
    assert len(client.get("/api/v1/hello/greetings").json()["items"]) == 1


def test_a_folder_is_checked_before_anything_is_created(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def ask(folder: Path | str) -> str | None:
        answer = client.post("/api/v1/core/workspaces/check-folder", json={"folder": str(folder)})
        assert answer.status_code == 200, answer.text
        problem: dict[str, str] | None = answer.json()["problem"]
        return problem["code"] if problem else None

    assert ask(tmp_path / "new" / "w") is None
    assert ask(tmp_path / "Dropbox" / "w") == "core.unsafe_folder"
    monkeypatch.setattr(disks, "free_bytes", lambda _folder: 5)
    assert ask(tmp_path / "new") == "core.disk_full"
    assert not (tmp_path / "new").exists()
    relative = client.post("/api/v1/core/workspaces/check-folder", json={"folder": "somewhere"})
    assert relative.json()["code"] == "core.folder_not_absolute"


def test_the_file_of_the_lock_can_be_read_while_it_is_held(tmp_path: Path) -> None:
    """A backup program or a virus scanner reads every file. Windows would refuse a byte that is locked."""
    file = tmp_path / "workspace.lock"
    first, second = workspace.FolderLock(file), workspace.FolderLock(file)
    assert first.take()
    assert file.read_bytes() == b""
    assert not second.take()
    first.release()
    assert second.take()
    second.release()


def test_a_lock_that_the_system_takes_back_late(tmp_path: Path) -> None:
    """On Windows, the lock of an engine that was killed is there for a moment after its end."""
    first, second = (workspace.FolderLock(tmp_path / "workspace.lock") for _ in range(2))
    assert first.take()
    assert not second.take(patience=0.2)
    late = threading.Timer(0.3, first.release)
    late.start()
    assert second.take(patience=20)
    late.join()
    second.release()

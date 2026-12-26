"""The workspace on the disk is unreadable without its key (DSK-12)."""

from __future__ import annotations

import io
import json
import os
import pickle
import random
import shutil
import sqlite3
import stat
import subprocess
import sys
import tomllib
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.security import (
    EncryptionMissingError,
    FileDamagedError,
    KeyFileDamagedError,
    Secret,
    SecretStoreState,
    WorkspaceDamagedError,
    WorkspaceFiles,
    WorkspaceLock,
    WorkspaceLockedError,
    WrongRecoveryKeyError,
)
from nx_engine.core.db import WorkspaceTooNewError
from nx_engine.core.ids import new_id
from nx_engine.modules.security.encryption import database, disk, private_folder, workspace
from nx_engine.modules.security.encryption.files import (
    EncryptedReader,
    EncryptedWriter,
    open_file,
)
from nx_engine.modules.security.encryption.keys import WorkspaceKey, last_group, new_recovery_key
from nx_engine.modules.security.encryption.workspace import KEY_FILE, Unlocked, WorkspaceKeeper
from nx_engine.modules.security.secret_store.for_tests import MemoryStore
from nx_engine.modules.security.secret_store.masking import Masker
from nx_engine.modules.security.tests.contract_suite import WorkspaceFilesSuite, says_what_to_do

MARKER = "marker-52c1-do-not-find-me"
KEY = bytes(range(32))


# --- The workspace -----------------------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "Arbeitsbereich Größe" / "default"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


def keeper(folder: Path, store: MemoryStore) -> WorkspaceKeeper:
    """As after a new start of the app."""
    return WorkspaceKeeper(folder, store, Masker())


def connect(opened: Unlocked) -> Any:
    return opened.connect(opened.folder / workspace.DATABASE)


def fill(opened: Unlocked, *, close: bool = True) -> Any:
    connection = connect(opened)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT)")
    connection.execute("INSERT INTO notes (text) VALUES (?)", (MARKER,))
    if close:
        connection.close()
    return connection


def notes(opened: Unlocked) -> list[str]:
    with closing(connect(opened)) as connection:
        return [row[0] for row in connection.execute("SELECT text FROM notes ORDER BY id")]


def make_plain(folder: Path, *, rows: int = 300) -> None:
    """A workspace of an early test version, with changes that are still in the WAL file."""
    path = folder / workspace.DATABASE
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.executescript(
            """
            PRAGMA journal_mode = WAL;
            PRAGMA user_version = 7;
            CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT);
            CREATE TABLE "odd ""name" (a TEXT, b BLOB, PRIMARY KEY (a)) WITHOUT ROWID;
            CREATE INDEX by_text ON notes (text);
            CREATE TRIGGER frozen BEFORE DELETE ON notes BEGIN SELECT RAISE(ABORT, 'frozen'); END;
            INSERT INTO "odd ""name" VALUES ('ä', x'00ff'), ('b', NULL);
            """
        )
        connection.executemany(
            "INSERT INTO notes (text) VALUES (?)", [(f"{MARKER} {n}",) for n in range(rows)]
        )
        copy = path.read_bytes(), path.with_name(path.name + "-wal").read_bytes()
    path.write_bytes(copy[0])  # as if the app had stopped without closing the database
    path.with_name(path.name + "-wal").write_bytes(copy[1])


def everything(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def lock_of(call: Callable[[], object]) -> WorkspaceLock:
    with pytest.raises(WorkspaceLockedError) as error:
        call()
    assert says_what_to_do(error.value)
    return error.value.reason


def test_nothing_on_the_disk_shows_the_content(folder: Path, store: MemoryStore) -> None:
    opened = keeper(folder, store).unlock()
    connection = fill(opened, close=False)  # the change is still in the WAL file
    with (folder / "one file").open("wb") as target:
        writer = opened.files.writer(target)
        writer.write(MARKER.encode() * 20)
        writer.finish("one file")
    files = everything(folder)
    assert {"workspace.db", "workspace.db-wal", "one file", KEY_FILE} <= files.keys()
    assert [name for name, content in files.items() if MARKER.encode() in content] == []
    connection.close()
    with (
        closing(sqlite3.connect(folder / workspace.DATABASE)) as other_tool,
        pytest.raises(sqlite3.DatabaseError, match="not a database"),
    ):
        other_tool.execute("SELECT * FROM notes")


def test_large_sorting_leaves_no_temporary_file(folder: Path, store: MemoryStore) -> None:
    """SQLite would otherwise write what does not fit in memory into the temporary folder."""
    with closing(connect(keeper(folder, store).unlock())) as connection:
        assert connection.execute("PRAGMA temp_store").fetchone()[0] in (0, 2)
        connection.execute("PRAGMA cache_size = 10")
        connection.execute("CREATE TABLE t (a TEXT)")
        connection.execute(
            "BEGIN"
        )  # not a transaction for each row, which takes too long on Windows
        connection.executemany("INSERT INTO t VALUES (?)", [(f"{MARKER}{n}",) for n in range(5000)])
        connection.execute("COMMIT")
        cursor = connection.execute("SELECT a FROM t ORDER BY substr(a, -3), a DESC")
        cursor.fetchone()
        if sys.platform == "linux":
            open_files = [
                os.readlink(link) for link in Path("/proc/self/fd").iterdir() if link.is_symlink()
            ]
            assert not [name for name in open_files if "etilqs" in name]


def test_the_workspace_opens_again(folder: Path, store: MemoryStore) -> None:
    first = keeper(folder, store).unlock()
    fill(first)
    assert first.key_is_saved
    assert notes(keeper(folder, store).unlock()) == [MARKER]


def test_a_changed_byte_in_the_database_is_found(folder: Path, store: MemoryStore) -> None:
    opened = keeper(folder, store).unlock()
    fill(opened)
    path = folder / workspace.DATABASE
    content = bytearray(path.read_bytes())
    content[-100] ^= 1
    path.write_bytes(content)
    with pytest.raises(database.driver().DatabaseError):
        notes(opened)


def test_a_damaged_start_is_not_a_reason_for_a_new_workspace(
    folder: Path, store: MemoryStore
) -> None:
    fill(keeper(folder, store).unlock())
    path = folder / workspace.DATABASE
    content = bytearray(path.read_bytes())
    content[2] ^= 1  # in the ID of the key: the key file has it too
    path.write_bytes(content)
    assert notes(keeper(folder, store).unlock()) == [MARKER]
    content[40] ^= 1
    path.write_bytes(content)
    with pytest.raises(WorkspaceDamagedError) as error:
        keeper(folder, store).unlock()
    assert says_what_to_do(error.value)
    assert path.read_bytes() == content


def test_the_core_reports_damage_behind_the_first_page(folder: Path, store: MemoryStore) -> None:
    """The names of many tables need more than one page, and a damaged one is no wrong key."""
    connection = fill(keeper(folder, store).unlock(), close=False)
    for number in range(200):
        connection.execute(f"CREATE TABLE another_table_with_a_long_name_{number} (text)")
    connection.close()
    path = folder / workspace.DATABASE
    content = path.read_bytes()
    path.write_bytes(content[:4096] + b"\xff" * (len(content) - 4096))
    opened = keeper(folder, store).unlock()
    with closing(connect(opened)) as again, pytest.raises(database.driver().DatabaseError):
        again.execute("SELECT count(*) FROM sqlite_master").fetchone()


def test_going_back_to_a_copy_needs_only_the_key(folder: Path, store: MemoryStore) -> None:
    opened = keeper(folder, store).unlock()
    fill(opened)
    path = folder / workspace.DATABASE
    copy = path.with_name("copy.db")
    with closing(connect(opened)) as source, closing(opened.connect(copy)) as target:
        source.backup(target)
    assert MARKER.encode() not in copy.read_bytes()
    path.write_bytes(b"damaged" * 1000)
    with pytest.raises(WorkspaceDamagedError):
        keeper(folder, store).unlock()
    again = keeper(folder, store).unlock(damaged=True)
    with closing(again.connect(copy)) as connection:
        assert connection.execute("SELECT text FROM notes").fetchall() == [(MARKER,)]


# --- The key is missing -------------------------------------------------------------------------------


def test_the_recovery_key_opens_the_workspace_on_another_computer(
    folder: Path, tmp_path: Path, store: MemoryStore
) -> None:
    here = keeper(folder, store)
    fill(here.unlock())
    assert here.recovery_made_at is None
    recovery_key = here.offer_recovery_key()
    here.confirm_recovery_key(last_group(recovery_key).lower())
    assert here.recovery_made_at is not None

    there = tmp_path / "other computer"
    shutil.copytree(folder, there)
    other_store = MemoryStore()
    before = everything(there)
    assert lock_of(keeper(there, other_store).unlock) is WorkspaceLock.NEEDS_RECOVERY_KEY
    assert everything(there) == before, "nothing may be written without the key"

    typed = recovery_key.reveal().lower().replace("-", "  ").replace("0", "o").replace("1", "l")
    opened = keeper(there, other_store).recover(typed)
    assert notes(opened) == [MARKER]
    assert opened.key_is_saved
    assert notes(keeper(there, other_store).unlock()) == [MARKER], "the key is saved from now on"


def test_wrong_recovery_keys(folder: Path, store: MemoryStore) -> None:
    here = keeper(folder, store)
    here.unlock()
    old = here.offer_recovery_key()
    here.confirm_recovery_key(last_group(old))
    new = here.offer_recovery_key()
    assert keeper(folder, MemoryStore()).recover(old.reveal()), "until the new one is confirmed"
    with pytest.raises(WrongRecoveryKeyError, match="last group"):
        here.confirm_recovery_key("0000")
    here.confirm_recovery_key(last_group(new))
    first = new.reveal()[0]
    typing_mistake = ("2" if first != "2" else "3") + new.reveal()[1:]
    for wrong, words in {
        old.reveal(): "newer one replaced it",
        typing_mistake: "typing mistake",
        new.reveal()[:-1]: "You entered 35",
        new.reveal()[:-1] + "U": "no letter U",
        "": "You entered 0",
    }.items():
        with pytest.raises(WrongRecoveryKeyError, match=words) as error:
            keeper(folder, MemoryStore()).recover(wrong)
        assert says_what_to_do(error.value)
        assert not wrong or wrong not in error.value.detail


def test_a_lost_key_without_a_recovery_key_is_said_plainly(
    folder: Path, store: MemoryStore
) -> None:
    fill(keeper(folder, store).unlock())
    before = everything(folder)
    assert lock_of(keeper(folder, MemoryStore()).unlock) is WorkspaceLock.KEY_LOST
    assert everything(folder) == before
    # Also without the key file: the database itself says which key it needs.
    (folder / KEY_FILE).unlink()
    assert lock_of(keeper(folder, MemoryStore()).unlock) is WorkspaceLock.KEY_LOST
    assert notes(keeper(folder, store).unlock()) == [MARKER]


def test_a_missing_database_beside_files_is_not_a_new_workspace(
    folder: Path, store: MemoryStore
) -> None:
    here = keeper(folder, store)
    fill(here.unlock())
    recovery_key = here.offer_recovery_key()
    here.confirm_recovery_key(last_group(recovery_key))
    (folder / workspace.FILES).mkdir()
    (folder / workspace.FILES / "ab12").write_bytes(b"content")
    (folder / workspace.DATABASE).unlink()
    for attempt in (
        keeper(folder, store).unlock,
        lambda: keeper(folder, MemoryStore()).recover(recovery_key.reveal()),
        keeper(folder, store).offer_recovery_key,
    ):
        with pytest.raises(WorkspaceDamagedError, match="database is missing"):
            attempt()
    assert not (folder / workspace.DATABASE).exists()


def test_a_locked_store(folder: Path, store: MemoryStore) -> None:
    store.state = SecretStoreState.LOCKED
    here = keeper(folder, store)
    assert lock_of(here.unlock) is WorkspaceLock.STORE_LOCKED
    assert everything(folder) == {}
    fill(here.unlock_store())
    store.state = SecretStoreState.LOCKED
    assert lock_of(keeper(folder, store).unlock) is WorkspaceLock.STORE_LOCKED


def test_a_computer_without_a_store(folder: Path) -> None:
    """The user enters the recovery key at each start. Nothing is saved in plain text."""
    no_store = MemoryStore()
    no_store.state = SecretStoreState.UNAVAILABLE
    here = keeper(folder, no_store)
    assert lock_of(here.unlock) is WorkspaceLock.NO_STORE
    assert everything(folder) == {}
    recovery_key = here.offer_recovery_key()
    assert everything(folder) == {}, "an offered key counts only when it was written down"
    opened = here.confirm_recovery_key(last_group(recovery_key))
    assert not opened.key_is_saved
    fill(opened)
    again = keeper(folder, no_store)
    assert lock_of(again.unlock) is WorkspaceLock.NEEDS_RECOVERY_KEY
    assert notes(again.recover(recovery_key.reveal())) == [MARKER]


def test_a_store_that_forgets_at_once(folder: Path) -> None:
    class Forgetful(MemoryStore):
        def write(self, key: str, value: str) -> None:
            pass

    assert lock_of(keeper(folder, Forgetful()).unlock) is WorkspaceLock.NO_STORE
    assert everything(folder) == {}


@pytest.mark.parametrize("text", ["", "{", "[]", '{"format": 1}', '{"format": "x"}'])
def test_a_damaged_key_file(folder: Path, store: MemoryStore, text: str) -> None:
    fill(keeper(folder, store).unlock())
    (folder / KEY_FILE).write_text(text)
    for damaged in (False, True):
        with pytest.raises(KeyFileDamagedError) as error:
            keeper(folder, MemoryStore()).unlock(damaged=damaged)
        assert says_what_to_do(error.value)
    # On the computer that has the key, the database says which one it needs.
    here = keeper(folder, store)
    assert notes(here.unlock()) == [MARKER]
    assert here.recovery_made_at is None
    assert (folder / KEY_FILE).read_text() == text
    here.confirm_recovery_key(last_group(here.offer_recovery_key()))
    assert here.recovery_made_at is not None


def test_a_workspace_of_a_newer_version(folder: Path, store: MemoryStore) -> None:
    keeper(folder, store).unlock()
    (folder / KEY_FILE).write_text('{"format": 2}')
    with pytest.raises(WorkspaceTooNewError):
        keeper(folder, store).unlock()


def test_without_a_store_the_key_is_known_until_the_engine_ends(
    folder: Path, tmp_path: Path
) -> None:
    no_store = MemoryStore()
    no_store.state = SecretStoreState.UNAVAILABLE
    known: dict[bytes, WorkspaceKey] = {}
    here = WorkspaceKeeper(folder, no_store, Masker(), known)
    fill(here.confirm_recovery_key(last_group(here.offer_recovery_key())))
    assert here.news == ["security.recovery_key_made"]
    moved = folder.rename(tmp_path / "moved")
    opened = WorkspaceKeeper(moved, no_store, Masker(), known).unlock()
    assert notes(opened) == [MARKER]
    assert not opened.key_is_saved


def test_the_key_file_holds_no_key(folder: Path, store: MemoryStore) -> None:
    here = keeper(folder, store)
    opened = here.unlock()
    recovery_key = here.offer_recovery_key()
    here.confirm_recovery_key(last_group(recovery_key))
    text = (folder / KEY_FILE).read_text()
    data = json.loads(text)
    (saved,) = store.items.values()
    assert saved not in text and recovery_key.reveal() not in text
    assert WorkspaceKey.from_text(saved) is not None
    assert data["recovery"]["key_id"] == data["key_id"]
    assert saved not in repr(opened) and saved not in repr(here.__dict__)


def test_keys_do_not_show_themselves() -> None:
    key = WorkspaceKey.new()
    assert repr(key) == f"WorkspaceKey({key.id.hex()})"
    assert key.derive("database") != key.derive("files")
    assert WorkspaceKey.from_text(key.to_text()) == key
    assert WorkspaceKey.from_text(key.to_text()[:-8]) is None
    with pytest.raises(TypeError):
        pickle.dumps(key)
    first, second = new_recovery_key(), new_recovery_key()
    assert first != second
    assert len(first.reveal()) == 44


# --- The first encryption -----------------------------------------------------------------------------


def test_a_workspace_of_an_early_version_is_changed_over(folder: Path, store: MemoryStore) -> None:
    make_plain(folder)
    for name in ("backups", "damaged/20261225"):
        (folder / name).mkdir(parents=True)
        with closing(sqlite3.connect(folder / workspace.DATABASE)) as source:
            source.execute("VACUUM INTO ?", (str(folder / name / "copy.db"),))
    broken = folder / "backups" / "broken.db"
    broken.write_bytes(b"SQLite format 3\x00" + MARKER.encode() * 500)
    assert MARKER.encode() in b"".join(everything(folder).values())
    here = keeper(folder, store)
    opened = here.unlock()
    assert here.news == ["security.workspace_encrypted"]
    assert MARKER.encode() not in b"".join(everything(folder).values())
    assert {Path(name).as_posix() for name in everything(folder)} == {
        workspace.DATABASE,
        KEY_FILE,
        "backups/copy.db",
        "backups/broken.db.locked",
        "damaged/20261225/copy.db.locked",
    }
    assert len(notes(opened)) == 300
    with closing(opened.connect(folder / "backups" / "copy.db")) as copy:
        assert copy.execute("SELECT count(*) FROM notes").fetchone() == (300,)
    with opened.files.reader(broken.with_name("broken.db.locked").open("rb"), broken.name) as kept:
        assert kept.read().endswith(MARKER.encode())
    with closing(connect(opened)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (7,)
        assert connection.execute('SELECT * FROM "odd ""name"').fetchall() == [
            ("b", None),
            ("ä", b"\x00\xff"),
        ]
        with pytest.raises(database.driver().IntegrityError, match="frozen"):
            connection.execute("DELETE FROM notes")
    again = keeper(folder, store)
    assert again.unlock() and again.news == []


_STOP = """
import os, sys
from pathlib import Path
from nx_engine.modules.security.encryption import database, disk
from nx_engine.modules.security.encryption.keys import WorkspaceKey
folder, step = Path(sys.argv[1]), sys.argv[2]
def stop(*_): os._exit(9)
if step == "before the copy": database._put_away_the_wal = stop
if step == "in the middle": disk.sync_file = stop
if step == "before the check": database._check_copy = stop
if step == "before the change": disk.replace = stop
if step == "after the change": disk.sync_folder = stop
database.encrypt(folder / "workspace.db", WorkspaceKey.from_text(sys.argv[3]))
"""


@pytest.mark.parametrize(
    "step",
    [
        "before the copy",
        "in the middle",
        "before the check",
        "before the change",
        "after the change",
    ],
)
def test_a_stop_during_the_first_encryption_loses_nothing(
    folder: Path, store: MemoryStore, step: str
) -> None:
    make_plain(folder)
    here = keeper(folder, store)
    key = here._make_and_save()
    stopped = subprocess.run(
        [sys.executable, "-c", _STOP, str(folder), step, key.to_text()], timeout=60, check=False
    )
    assert stopped.returncode == 9
    kind, _ = database.look_at(folder / workspace.DATABASE)
    after = step == "after the change"
    assert kind is (database.Kind.ENCRYPTED if after else database.Kind.PLAIN)
    opened = keeper(folder, store).unlock()
    assert len(notes(opened)) == 300
    assert MARKER.encode() not in b"".join(everything(folder).values())
    assert not list(folder.glob("*being-encrypted*"))


def test_a_copy_that_is_not_the_same_is_thrown_away(
    folder: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_plain(folder)
    sync = disk.sync_file

    def lose_a_row(draft: Path) -> None:
        (saved,) = store.items.values()
        key = WorkspaceKey.from_text(saved)
        with closing(database.connect(draft, key)) as connection:
            connection.execute("UPDATE notes SET text = 'other' WHERE id = 200")
        sync(draft)

    monkeypatch.setattr(disk, "sync_file", lose_a_row)
    with pytest.raises(WorkspaceDamagedError, match="not the same") as error:
        keeper(folder, store).unlock()
    assert says_what_to_do(error.value)
    assert database.look_at(folder / workspace.DATABASE)[0] is database.Kind.PLAIN
    assert not list(folder.glob("*being-encrypted*"))
    monkeypatch.undo()
    assert len(notes(keeper(folder, store).unlock())) == 300


_READ = """
import sqlite3, sys
connection = sqlite3.connect(sys.argv[1], isolation_level=None)
connection.execute("BEGIN")
print(connection.execute("SELECT count(*) FROM notes").fetchone()[0], flush=True)
sys.stdin.read()
"""


def test_another_program_has_the_plain_workspace_open(
    folder: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_plain(folder)
    path = folder / workspace.DATABASE
    with subprocess.Popen(
        [sys.executable, "-c", _READ, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as other:
        assert other.stdout is not None
        assert other.stdout.readline() == "300\n"
        with monkeypatch.context() as short_wait:
            short_wait.setattr(database, "WAIT_SECONDS", 0.1)
            with pytest.raises(WorkspaceDamagedError, match="Another program"):
                keeper(folder, store).unlock()
        assert database.look_at(path)[0] is database.Kind.PLAIN
        other.communicate(timeout=30)
    assert len(notes(keeper(folder, store).unlock())) == 300


def test_a_damaged_plain_workspace_stays_as_it_is(folder: Path, store: MemoryStore) -> None:
    make_plain(folder)
    path = folder / workspace.DATABASE
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    content = bytearray(path.read_bytes())
    assert len(content) > 4096 * 4
    content[4096 * 2 :] = b"\xff" * (len(content) - 4096 * 2)
    path.write_bytes(content)
    with pytest.raises(WorkspaceDamagedError):
        keeper(folder, store).unlock()
    assert database.look_at(path)[0] is database.Kind.PLAIN
    assert path.read_bytes()[4096 * 2 :] == content[4096 * 2 :]


# --- The library --------------------------------------------------------------------------------------


def test_the_library_of_this_system_encrypts() -> None:
    assert database.check_library().startswith("4.")


@pytest.mark.parametrize(
    "system", ["win_amd64", "macosx_11_0_arm64", "macosx_10_13_x86_64", "manylinux_2_28_x86_64"]
)
def test_each_system_has_a_finished_library(system: str) -> None:
    """Otherwise the installer of that system would be built without it, or with one that a
    compiler on the build machine made."""
    lock = next(
        folder / "uv.lock" for folder in Path(__file__).parents if (folder / "uv.lock").exists()
    )
    packages = tomllib.loads(lock.read_text(encoding="utf-8"))["package"]
    [package] = [package for package in packages if package["name"] == "sqlcipher3"]
    files = [wheel["url"].rpartition("/")[2] for wheel in package["wheels"]]
    assert [file for file in files if "cp312-cp312-" in file and system in file]


def test_without_the_library_nothing_opens(
    folder: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(keeper(folder, store).unlock())
    before = everything(folder)
    monkeypatch.setitem(sys.modules, "sqlcipher3", None)
    monkeypatch.setitem(sys.modules, "sqlcipher3.dbapi2", None)
    with pytest.raises(EncryptionMissingError) as error:
        keeper(folder, store).unlock()
    assert says_what_to_do(error.value)
    assert everything(folder) == before


# --- Files -------------------------------------------------------------------------------------------


class TestFiles(WorkspaceFilesSuite):
    @pytest.fixture
    def files(self, folder: Path, store: MemoryStore) -> WorkspaceFiles:
        return keeper(folder, store).unlock().files


def sealed(content: bytes, *, name: str = "name", part: int = 64) -> bytes:
    target = io.BytesIO()
    writer = EncryptedWriter(target, key=KEY, part=part)
    writer.write(content)
    writer.finish(name)
    return target.getvalue()


def unsealed(data: bytes, *, name: str = "name") -> bytes:
    return open_file(io.BytesIO(data), key=KEY, name=name).read()


@pytest.mark.parametrize("size", [0, 1, 63, 64, 65, 128, 1000])
def test_any_place_can_be_read(size: int) -> None:
    content = random.Random(size).randbytes(size)
    data = sealed(content)
    assert unsealed(data) == content
    reader = open_file(io.BytesIO(data), key=KEY, name="name")
    assert reader.seek(0, os.SEEK_END) == size
    for start in range(0, size + 3, 7):
        reader.seek(start)
        assert reader.read(70) == content[start : start + 70]


def test_pieces_of_any_size_give_the_same_file() -> None:
    content = random.Random(1).randbytes(1000)
    target = io.BytesIO()
    writer = EncryptedWriter(target, key=KEY, part=64)
    for start in range(0, 1000, 13):
        assert writer.write(memoryview(content)[start : start + 13]) in (13, 1000 % 13)
    writer.finish("name")
    assert unsealed(target.getvalue()) == content
    assert len(target.getvalue()) == 44 + 1000 + 16 * 16
    assert target.getvalue() != sealed(content), "each file has its own salt"


def test_a_file_that_cannot_be_read_is_not_left_open(tmp_path: Path) -> None:
    """Windows neither replaces nor deletes an open file, and a readable one of an early version is replaced."""
    source = (tmp_path / "plain").open("wb+")
    source.write(b"not encrypted" * 10)
    source.seek(0)
    with pytest.raises(FileDamagedError):
        open_file(source, key=bytes(32), name="plain")
    assert source.closed


def test_every_changed_byte_is_found() -> None:
    data = sealed(b"x" * 150)
    for place in range(len(data)):
        changed = bytearray(data)
        changed[place] ^= 0x10
        with pytest.raises(FileDamagedError):
            unsealed(bytes(changed))


def test_a_cut_file_and_moved_parts_are_found() -> None:
    data = sealed(b"a" * 64 + b"b" * 64 + b"c" * 10)
    for end in range(len(data)):
        with pytest.raises(FileDamagedError):
            unsealed(data[:end])
    head, first, second, rest = data[:44], data[44:124], data[124:204], data[204:]
    for wrong in (
        head + second + first + rest,
        head + first + rest,
        head + first + second + second + rest,
        data + b"more",
        sealed(b"")[:44] + data[44:],
    ):
        with pytest.raises(FileDamagedError):
            unsealed(wrong)


def test_a_damaged_part_does_not_stop_reading_the_others() -> None:
    data = bytearray(sealed(b"a" * 64 + b"b" * 64 + b"c" * 10))
    data[130] ^= 1
    reader = EncryptedReader(io.BytesIO(bytes(data)), key=KEY, name="name")
    assert reader.read(64) == b"a" * 64
    reader.seek(128)
    assert reader.read() == b"c" * 10


# --- Private folders for workers -----------------------------------------------------------------------


@pytest.fixture
def private(folder: Path) -> Path:
    return folder / workspace.PRIVATE


def test_a_private_folder_is_gone_afterwards(private: Path) -> None:
    with private_folder.Folder(private) as opened:
        inside = opened.path / "weights" / "model.safetensors"
        inside.parent.mkdir()
        inside.write_text(MARKER)
        inside.chmod(stat.S_IREAD)
        if sys.platform != "win32":
            assert stat.S_IMODE(opened.path.stat().st_mode) == 0o700
            assert stat.S_IMODE(private.stat().st_mode) == 0o700
    assert list(private.iterdir()) == []


def test_a_new_start_empties_what_was_left(folder: Path, store: MemoryStore) -> None:
    files = keeper(folder, store).unlock().files
    for some in (files, files.for_project(new_id())):
        left = some.private_folder()
        (left.path / "model").write_text(MARKER)
        assert keeper(folder, store).unlock()
        assert MARKER.encode() not in b"".join(everything(folder).values())
        assert not left.path.exists()
        left.close()  # a second time does no harm


def test_a_link_in_a_private_folder_does_not_lead_out(tmp_path: Path, private: Path) -> None:
    outside = tmp_path / "documents of the user"
    outside.mkdir()
    (outside / "letter").write_text("keep me")
    opened = private_folder.Folder(private)
    try:
        (opened.path / "link").symlink_to(outside, target_is_directory=True)
        (private / "another link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("not run: this Windows account may not make links")
    opened.close()
    private_folder.empty(private)
    assert list(private.iterdir()) == []
    assert (outside / "letter").read_text() == "keep me"


def test_a_locked_folder_shows_nothing(folder: Path, store: MemoryStore) -> None:
    files = keeper(folder, store).unlock().files
    run = folder / "runs" / "sample" / "data"
    run.mkdir(parents=True)
    (run / "rows.jsonl").write_text(MARKER * 1000)
    files.lock_folder(folder / "runs")
    assert MARKER.encode() not in b"".join(everything(folder).values())
    files.unlock_folder(folder / "runs")
    assert (run / "rows.jsonl").read_text() == MARKER * 1000


@pytest.mark.parametrize("step", ["sync_file", "replace"])
@pytest.mark.parametrize("nth", [1, 2])
@pytest.mark.parametrize("unlocking", [False, True])
def test_a_stop_while_a_folder_is_locked_loses_nothing(
    folder: Path,
    store: MemoryStore,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    nth: int,
    unlocking: bool,
) -> None:
    files = keeper(folder, store).unlock().files
    run = folder / "run"
    run.mkdir()
    content = {"a": "first " + MARKER, "b": "second " + MARKER}
    for name, text in content.items():
        (run / name).write_text(text)
    if unlocking:
        files.lock_folder(run)
    real, calls = getattr(disk, step), iter(range(1, 100))

    def stops(*paths: Path) -> None:
        if next(calls) == nth:
            raise KeyboardInterrupt
        real(*paths)

    with monkeypatch.context() as patch:
        patch.setattr(disk, step, stops)
        with pytest.raises(KeyboardInterrupt):
            (files.unlock_folder if unlocking else files.lock_folder)(run)

    files.lock_folder(run)
    assert MARKER.encode() not in b"".join(everything(folder).values())
    files.unlock_folder(run)
    assert {path.name: path.read_text() for path in run.iterdir()} == content


def test_a_link_in_a_folder_of_a_worker_is_left_alone(
    tmp_path: Path, folder: Path, store: MemoryStore
) -> None:
    letter = tmp_path / "letter of the user"
    letter.write_text("keep me")
    run = folder / "run"
    run.mkdir()
    try:
        (run / "link").symlink_to(letter)
    except OSError:
        pytest.skip("not run: this Windows account may not make links")
    keeper(folder, store).unlock().files.lock_folder(run)
    assert letter.read_text() == "keep me"
    assert [path.name for path in run.iterdir()] == ["link"]


def test_secret_is_what_the_contract_says() -> None:
    assert isinstance(new_recovery_key(), Secret)

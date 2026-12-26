"""Backups of a team server, and the way back (E02.3, NFR-9). Needs NX_TEST_POSTGRES_URL."""

from __future__ import annotations

import base64
import io
import os
import random
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine import restored_files
from nx_engine.__main__ import main
from nx_engine.core import artifacts, backup_watch, db, host, jobs, registry, server
from nx_engine.core.api import create_app
from nx_engine.core.backup import (
    BACKUP,
    TEST,
    Digest,
    RowsHiddenError,
    Table,
    make,
    quoted,
    snapshot,
    tables,
)
from nx_engine.core.backup_place import (
    BackupDamagedError,
    BackupKeyMissingError,
    BackupPlaceFullError,
    Place,
)
from nx_engine.core.errors import AppError
from nx_engine.core.ids import new_id
from nx_engine.core.jobs import JobState
from nx_engine.core.models import JobRow, ServerRow
from nx_engine.core.modules import ModuleInfo, all_modules, enabled_modules
from nx_engine.core.object_storage import ObjectStore, StorageFullError
from nx_engine.core.restore import DatabaseNotEmptyError, NoRoomToTryError, restore, try_out
from nx_engine.core.settings import BackupSettings, Settings
from nx_engine.modules.security.encryption.server_key import ServerKeyError
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import new_postgres

KEY = "a made-up key for backups, line one"
NEWER_KEY = "another made-up key, which came later"
API = "/api/v1/core/server"


@pytest.fixture
def settings(server_settings: Settings, with_tables: Callable[..., None]) -> Settings:
    """A server that makes backups when a test says so, and not by itself. It has every module."""
    assert server_settings.server
    there = replace(server_settings.server.bucket, name="backups")
    backup = BackupSettings(there, keys=(KEY,))
    settings = replace(
        server_settings,
        enable_modules=frozenset(module.name for module in all_modules()),
        disable_modules=frozenset(),
        server=replace(server_settings.server, backup=backup, secrets=("database-password", "old")),
    )
    with_tables(settings, separated=True)
    return settings


@pytest.fixture(autouse=True)
def by_hand(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_watch, "_start_due", lambda _now: None)


def modules(settings: Settings) -> list[ModuleInfo]:
    return list(enabled_modules(settings.enable_modules, settings.disable_modules))


@contextmanager
def running(settings: Settings) -> Iterator[TestClient]:
    """Starts this server. One that runs already stops first, because a process holds one server."""
    if host._current:
        host._current.stop()
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(create_app(settings), "http://nx.example.com", headers=headers) as client:
        assert client.get("/health/ready").json()["status"] == "ready", client.get(
            "/health/ready"
        ).text
        yield client


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """A server whose database hides the rows of a project, as it does when each person signs in."""
    server.migrate(settings, modules(settings))
    with running(settings) as client:
        yield client


@contextmanager
def another_cluster(settings: Settings, tmp_path: Path) -> Iterator[Settings]:
    """An empty installation with another name, database and folder in the storage. It has the same backups."""
    assert settings.server
    with new_postgres() as address:
        url = sa.make_url(with_a_user_of_its_own(address))
        name = f"tests/{url.database}"
        yield replace(
            settings,
            data_dir=tmp_path / "another cluster",
            server=replace(
                settings.server,
                installation=name,
                database=replace(
                    settings.server.database,
                    host=url.host or "",
                    port=url.port or 5432,
                    name=url.database or "",
                ),
                bucket=replace(settings.server.bucket, prefix=name),
                secrets=("database-password",),
            ),
        )


def place_of(settings: Settings, tmp_path: Path) -> Place:
    assert settings.server
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return Place(settings.server, scratch)


def fill_every_table(rows: int = 5) -> set[str]:
    """Put made-up rows into every table, and return the tables that took some."""
    chance = random.Random(209)
    metadata = sa.MetaData()
    engine = db.current().engine
    metadata.reflect(engine)
    filled = set()
    values: dict[tuple[str, str], list[Any]] = {}
    with engine.begin() as connection:
        for table in metadata.sorted_tables:
            if table.name.startswith(("alembic", "core_")):
                continue
            for number in range(rows):
                row = {
                    column.name: _made_up(column, number, values, chance)
                    for column in table.columns
                    if not (column.nullable and chance.random() < 0.3)
                }
                try:
                    with connection.begin_nested():
                        connection.execute(table.insert().values(**row))
                except sa.exc.DBAPIError:  # a rule of the table that this does not know
                    continue
                filled.add(table.name)
                for name, value in row.items():
                    values.setdefault((table.name, name), []).append(value)
    return filled


def _made_up(
    column: sa.Column[Any], number: int, values: dict[tuple[str, str], list[Any]], chance: Any
) -> Any:
    for link in column.foreign_keys:
        there = values.get((link.column.table.name, link.column.name))
        return chance.choice(there) if there else None
    kind = column.type.python_type
    if kind is date:
        return date(2026, 12, 1 + number)
    if kind is str:
        # Everything that has a meaning in the text of `COPY`, and letters from outside ASCII.
        return f"{uuid.UUID(int=chance.getrandbits(128))}"[
            : getattr(column.type, "length", 0) or 36
        ]
    if kind is int:
        return 1 + number
    if kind is bool:
        return chance.random() < 0.5
    if kind is float:
        return chance.random()
    if kind is datetime:
        return datetime(2026, 12, 25, number, tzinfo=UTC)
    if kind is bytes:
        return chance.randbytes(20)
    return {"text": "Größe\t\\N\n\\.\r", "number": number}


def digests(settings: Settings) -> dict[str, tuple[int, str]]:
    """Return the number of rows and the digest of every table, as an admin of the database sees them."""
    assert settings.server
    admin = sa.make_url(os.environ["NX_TEST_POSTGRES_URL"])
    database = replace(
        settings.server.database, user=admin.username or "", password=str(admin.password)
    )
    found = {}
    with snapshot(replace(settings.server, database=database)) as cursor:
        for table in tables(cursor):
            rows = Digest()
            cursor.execute(Table(table.name, table.columns, ()).rows(), stream=rows)
            found[table.name] = rows.rows, rows.text()
    return found


def store(content: bytes, name: str) -> str:
    digest = artifacts.put(io.BytesIO(content), "documents")
    artifacts.use(digest, "tests.thing", name, label=name)
    return digest


@pytest.fixture
def locks() -> Iterator[list[int]]:
    """How many things each transaction had locked at its end."""
    seen: list[int] = []

    def count(connection: sa.Connection) -> None:
        cursor = connection.connection.cursor()
        cursor.execute(
            "SELECT count(DISTINCT (locktype, relation, classid, objid)) FROM pg_locks "
            "WHERE pid = pg_backend_pid() AND NOT fastpath"
        )
        seen.append(cursor.fetchone()[0])  # type: ignore[index]

    sa.event.listen(sa.Engine, "commit", count)
    yield seen
    sa.event.remove(sa.Engine, "commit", count)


# --- There and back ------------------------------------------------------------------------------------------------


def test_a_restore_brings_everything_back(
    settings: Settings,
    client: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    locks: list[int],
) -> None:
    client.post("/api/v1/hello/greetings", json={"name": "Zoë \\N\t\\."})
    filled = fill_every_table()
    for part in ("projects", "datasets", "registry", "router", "security", "evaluation"):
        assert any(name.startswith(f"{part}_") for name in filled), part
    # One small file, one of several pieces, and one that is empty.
    files = {store(it, str(len(it))): it for it in (b"small", random.randbytes(20_000_000), b"")}
    earlier = digests(settings)
    done = jobs.wait(jobs.submit(BACKUP), seconds=120)
    assert done.state is JobState.SUCCEEDED, done.reason
    before = digests(settings)
    # The app goes on working while it makes a backup. Nobody can say what such a table held in that moment.
    moving = {name for name, content in before.items() if content != earlier[name]}
    assert len(moving) < 8, moving
    failed_at = datetime.now(UTC) + timedelta(minutes=20)

    with another_cluster(settings, tmp_path) as other:
        assert settings.server
        assert other.server
        old_place = settings.server.bucket.prefix
        report = restore(other, modules(other), "latest", prefix=old_place, failed_at=failed_at)
        assert report
        assert report.is_complete
        # When this fails, raise `server.LOCKS`, and `max_locks_per_transaction` in server/README.md with it.
        assert 1_000 < max(locks) < server.LOCKS * 0.9
        after = digests(other)
        assert report.rows_by_part["registry"] == sum(
            rows for name, (rows, _) in after.items() if name.startswith("registry_")
        )
        # These are the ones that a restore changes, the backup that was still running, and what goes on meanwhile.
        for name in {"core_server", "core_jobs", "core_events", "projects_message_heard"} | moving:
            del before[name], after[name]
        # The old server goes on sending its messages, and notes each attempt.
        if "projects_deliveries" in before:
            assert after.pop("projects_deliveries")[0] == before.pop("projects_deliveries")[0]
        assert after == before
        assert report.files == 3
        assert report.secrets == ["old"]
        assert 20 * 60 <= (report.lost_seconds or 0) < 25 * 60
        text = report.text()
        assert "Time to restore: 0 h 0 min" in text
        assert "The target of 4 h (NFR-9, proposed) is met." in text
        assert "Data lost: 0 h 20 min" in text

        # A second call, as after a `helm upgrade`, changes nothing.
        assert restore(other, modules(other), "latest", prefix=old_place) is None
        with pytest.raises(DatabaseNotEmptyError):
            restore(other, modules(other), str(uuid.uuid4()), prefix=old_place)
        with running(other) as restored:
            names = [it["name"] for it in restored.get("/api/v1/hello/greetings").json()["items"]]
            assert "Zoë \\N\t\\." in names
            for digest, content in files.items():
                with artifacts.open(digest) as file:
                    assert file.read() == content
            assert artifacts.look_for_missing() == 0
            # New rows get numbers after the old ones, and the rules of the tables hold again.
            with pytest.raises(sa.exc.DBAPIError), db.session() as session:
                session.execute(sa.text("UPDATE cost_entries SET id = id"))


@pytest.fixture
def encryption_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The secret of a server that encrypts its files."""
    monkeypatch.setenv("NX_SECRETS_DIR", str(tmp_path))
    file = tmp_path / "encryption-key"
    file.write_text(base64.b64encode(random.randbytes(32)).decode())
    return file


def test_encrypted_files_can_be_read_after_a_restore(
    encryption_key: Path, settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    """The key of a server lies locked in its database, and each project has a key made from it."""
    assert settings.server
    word, project = b"a word from a document", str(uuid.uuid4())
    of_all = store(word, "for everybody")
    with artifacts.working_for(project):
        of_one = store(word * 2, "for a project")
    make(settings.server, place_of(settings, tmp_path))
    old_place = settings.server.bucket.prefix
    with another_cluster(settings, tmp_path) as other:
        assert other.server
        right = encryption_key.read_text()
        encryption_key.write_text(base64.b64encode(random.randbytes(32)).decode())
        with pytest.raises(ServerKeyError, match="none of those in the secret of this server"):
            restore(other, modules(other), "latest", prefix=old_place, key=restored_files.KEY)
        assert digests(other) == {}
        there = server.storage_of(other.server)
        assert there.size(of_all) is None

        encryption_key.write_text(right)
        assert restore(other, modules(other), "latest", prefix=old_place, key=restored_files.KEY)
        for name in (of_all, artifacts.name_of(of_one, project)):
            with there.open(name) as raw:
                assert word not in raw.read()
        with running(other):
            with artifacts.open(of_all) as file:
                assert file.read() == word
            with artifacts.open(of_one, project_id=project) as file:
                assert file.read() == word * 2


def test_the_command_prints_the_report_and_the_list(
    settings: Settings,
    client: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert settings.server
    made = make(settings.server, place_of(settings, tmp_path))
    with another_cluster(settings, tmp_path) as other:
        monkeypatch.setattr("nx_engine.core.server_settings.read", lambda _environment: other)
        old = ["--mode", "server", "--backup-prefix", settings.server.bucket.prefix]
        assert main([*old, "--list-backups"]) == 0
        listed = capsys.readouterr().out
        assert made.head.id in listed
        assert "UTC  complete" in listed
        at = made.head.snapshot_at + timedelta(minutes=59)
        assert main([*old, "--restore", made.head.id, "--failed-at", at.isoformat()]) == 0
        printed = capsys.readouterr().out
        assert "Data lost: 0 h 59 min 0 s. The target of 1 h (NFR-9, proposed) is met." in printed
        assert main([*old, "--restore", made.head.id]) == 0
        assert capsys.readouterr().out == ""


def test_a_database_with_content_is_never_touched(settings: Settings, tmp_path: Path) -> None:
    assert settings.server
    server.migrate(settings, modules(settings))
    with running(settings):
        pass  # It fills some tables. From here on nobody else writes, so the digests can be compared.
    make(settings.server, place_of(settings, tmp_path))
    before = digests(settings)
    with pytest.raises(DatabaseNotEmptyError):
        restore(settings, modules(settings), "latest")
    assert digests(settings) == before


def test_a_restore_that_stopped_goes_on(
    settings: Settings, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings.server
    for number in range(3):
        store(random.randbytes(1000), str(number))
    place = place_of(settings, tmp_path)
    head = make(settings.server, place).head
    [table] = [it for it in place.index(head)["tables"] if it["name"] == "core_file_uses"]
    real = Place.get

    def broken(self: Place, name: str) -> bytes:
        if name in table["pieces"]:
            raise OSError("the network is gone")
        return real(self, name)

    with another_cluster(settings, tmp_path) as other:
        old = settings.server.bucket.prefix
        monkeypatch.setattr(Place, "get", broken)
        with pytest.raises(AppError):
            restore(other, modules(other), "latest", prefix=old)
        assert digests(other) == {}
        monkeypatch.setattr(Place, "get", real)
        added: list[str] = []
        monkeypatch.setattr(ObjectStore, "add", lambda *args: added.append(args[2]))
        assert restore(other, modules(other), "latest", prefix=old)
        assert added == []  # The files came with the first try.


# --- While people work ------------------------------------------------------------------------------------------------


def test_a_backup_during_heavy_writing_fits_together(
    settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    assert settings.server
    stop = threading.Event()
    written: list[int] = []

    def write(writer: int) -> None:
        chance = random.Random(writer)
        mine: list[str] = []
        while not stop.is_set():
            name = f"{writer}-{len(written)}"
            store(chance.randbytes(2000), name)
            mine.append(name)
            written.append(1)
            if len(mine) > 5:
                artifacts.release("tests.thing", mine.pop(0))
            stop.wait(0.02)  # All of this shares one process with the backup and the storage.

    writers = [threading.Thread(target=write, args=(number,)) for number in range(3)]
    for writer in writers:
        writer.start()
    try:
        place = place_of(settings, tmp_path)
        while len(written) < 20:
            threading.Event().wait(0.01)
        for _ in range(2):
            so_far = len(written)
            made = make(settings.server, place)
            assert len(written) > so_far, "nobody wrote during the backup"
            assert made.head.is_complete
            # This compares every row, every file, and that each object has its files.
            assert try_out(settings.server, place, made.head).files > 0
    finally:
        stop.set()
        for writer in writers:
            writer.join()


def test_the_backup_has_the_rows_of_every_project(settings: Settings, client: TestClient) -> None:
    assert settings.server
    fill_every_table()
    rows = {name: count for name, (count, _) in digests(settings).items()}
    with snapshot(settings.server) as cursor:
        separate = "SELECT relname FROM pg_class WHERE relforcerowsecurity ORDER BY 1"
        cursor.execute(separate)
        hidden = [name for (name,) in cursor.fetchall() if rows[name]]
        assert len(hidden) > 50
        for name in hidden:
            cursor.execute(f"SELECT count(*) FROM {quoted(name)}")
            assert cursor.fetchone()[0] == rows[name], name


@pytest.mark.parametrize("rule", ["USING (id <> 'x')", "AS RESTRICTIVE USING (true)", ""])
def test_a_rule_that_could_hide_rows_stops_the_backup(
    rule: str, settings: Settings, client: TestClient
) -> None:
    assert settings.server
    with db.current().engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE of_a_customer (id text PRIMARY KEY)"))
        connection.execute(sa.text("ALTER TABLE of_a_customer ENABLE ROW LEVEL SECURITY"))
        connection.execute(sa.text("ALTER TABLE of_a_customer FORCE ROW LEVEL SECURITY"))
        if rule:
            connection.execute(sa.text(f"CREATE POLICY own ON of_a_customer {rule}"))
    with pytest.raises(RowsHiddenError, match="of_a_customer"), snapshot(settings.server):
        pass


def test_a_file_that_is_gone_makes_the_backup_incomplete(
    settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    assert settings.server
    kept, lost = store(b"kept", "kept"), store(b"lost", "lost")
    storage = server.storage_of(settings.server)
    storage.delete(lost)
    ended = jobs.wait(jobs.submit(BACKUP), seconds=60)
    assert (ended.state, ended.code) == (JobState.FAILED, "core.backup_incomplete")
    assert lost[:12] in (ended.reason or "")
    place = place_of(settings, tmp_path)
    [head] = place.heads()
    assert not head.is_complete
    with pytest.raises(AppError, match="no complete backup"):
        place.find("latest")
    report = try_out(settings.server, place, head)
    assert [file["name"] for file in report.missing] == [lost]
    assert "NOT COMPLETE" in report.text()
    # From now on the app knows that this file is gone. No backup can change that, so the next one is complete.
    artifacts.look_for_missing()
    made = make(settings.server, place)
    assert made.head.is_complete
    assert place.index(made.head)["missing_before"] == [lost]
    with another_cluster(settings, tmp_path) as other:
        restore(other, modules(other), "latest", prefix=settings.server.bucket.prefix)
        assert other.server
        assert server.storage_of(other.server).size(kept) == 4


def test_the_next_backup_writes_only_what_is_new(
    settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    assert settings.server
    store(random.randbytes(12_000_000), "large")
    place = place_of(settings, tmp_path)
    first = make(settings.server, place)
    store(b"one more", "small")
    second = make(settings.server, place_of(settings, tmp_path))
    # The new file, the few tables that changed, the list of the files, and the list of all pieces.
    assert second.written < first.written / 2
    assert try_out(settings.server, place_of(settings, tmp_path), second.head).files == 2


# --- Damage and keys ---------------------------------------------------------------------------------------------------


def damage(settings: Settings, piece: str, change: bytes | None) -> None:
    """Change a piece in the bucket, or take it away."""
    from nx_engine.core.object_storage import open_bucket

    assert settings.server
    assert settings.server.backup
    there = settings.server.backup.bucket
    pieces = open_bucket(
        replace(settings.server, bucket=replace(there, prefix=f"{there.prefix}/pieces"))
    )
    if change is None:
        pieces.delete(piece)
        return
    settings.data_dir.mkdir(exist_ok=True)
    file = settings.data_dir / "damaged"
    file.write_bytes(change)
    pieces.add(file, piece)


@pytest.mark.parametrize("change", [None, b"", b"something else", "one bit"])
def test_the_test_restore_finds_damage_and_the_next_backup_repairs_it(
    change: bytes | str | None, settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    assert settings.server
    digest = store(b"a made-up document", "document")
    watch = backup_watch.Watch()
    assert jobs.wait(jobs.submit(BACKUP), seconds=60).state is JobState.SUCCEEDED
    passed = jobs.wait(jobs.submit(TEST), seconds=60)
    assert passed.state is JobState.SUCCEEDED, passed.reason
    watch.look()
    assert client.get(f"{API}/backups").json()["problems"] == []

    place = place_of(settings, tmp_path)
    piece = place.key.name_of(b"a made-up document")
    if change == "one bit":
        with place._pieces.open(piece) as file:
            sealed = bytearray(file.read())
        sealed[-1] ^= 1
        change = bytes(sealed)
    assert not isinstance(change, str)
    damage(settings, piece, change)
    failed = jobs.wait(jobs.submit(TEST), seconds=60)
    assert (failed.state, failed.code) == (JobState.FAILED, "core.backup_damaged")
    watch.look()
    status = client.get(f"{API}/backups").json()
    assert [it["code"] for it in status["problems"]] == ["core.backup_test_failed"]
    assert "gone or were changed" in status["problems"][0]["detail"]
    assert _alerts() == ["core.backup_test_failed"]
    with another_cluster(settings, tmp_path) as other, pytest.raises(BackupDamagedError):
        restore(other, modules(other), "latest", prefix=settings.server.bucket.prefix)

    jobs.wait(jobs.submit(BACKUP), seconds=60)
    again = jobs.wait(jobs.submit(TEST), seconds=60)
    assert again.state is JobState.SUCCEEDED, again.reason
    assert client.get(f"{API}/backups").json()["problems"] == []
    assert artifacts.check(digest) is artifacts.FileState.OK


def _alerts() -> list[str]:
    """What the activity log says about backups."""
    from nx_engine.contracts.security import AuditFilter, Security

    found = registry.get(Security).audit.search(AuditFilter(action="core.backup_alert"))
    return [str(entry.object_id) for entry in found.entries]


def test_a_list_that_was_changed_is_refused(
    settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    assert settings.server
    place = place_of(settings, tmp_path)
    head = make(settings.server, place).head
    with place._lists.open(head.id) as file:
        text = file.read()
    changed = tmp_path / "list"
    changed.write_bytes(text.replace(b'"is_complete": true', b'"is_complete": false'))
    place._lists.add(changed, head.id)
    with pytest.raises(BackupDamagedError, match="its list was changed"):
        place.index(place.find(head.id))


def test_an_older_key_still_opens_its_backups(
    settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    assert settings.server
    assert settings.server.backup
    old = place_of(settings, tmp_path)
    first = make(settings.server, old).head

    def with_keys(*keys: str) -> Settings:
        assert settings.server
        assert settings.server.backup
        backup = replace(settings.server.backup, keys=keys)
        return replace(settings, server=replace(settings.server, backup=backup))

    rotated = with_keys(NEWER_KEY, KEY)
    assert rotated.server
    place = place_of(rotated, tmp_path)
    second = make(rotated.server, place).head
    assert second.key_id != first.key_id
    for head in (first, second):
        assert try_out(rotated.server, place, head).rows == head.rows
    # Without the older key, the answer names the one that is needed, and nothing is removed by mistake.
    without = place_of(with_keys(NEWER_KEY), tmp_path)
    with pytest.raises(BackupKeyMissingError, match=f"sealed with the backup key {first.key_id}"):
        without.index(first)
    pieces = without.known().copy()
    without.mine.clear()
    without.clean_up(now=datetime.now(UTC))
    assert without.known() == pieces
    with (
        another_cluster(with_keys(NEWER_KEY), tmp_path) as other,
        pytest.raises(BackupKeyMissingError, match=first.key_id),
    ):
        restore(other, modules(other), first.id, prefix=settings.server.bucket.prefix)


# --- Removing ----------------------------------------------------------------------------------------------------------


def test_only_what_has_expired_goes_and_never_what_is_held(
    settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    assert settings.server
    place = place_of(settings, tmp_path)
    heads = []
    for number in range(4):
        store(random.randbytes(1000), str(number))
        heads.append(make(settings.server, place).head)
    daily, held, short, newest = heads
    # The first one of a day stays for 35 days, and the others for 48 hours.
    assert daily.expires_at - daily.snapshot_at == timedelta(days=35)
    assert short.expires_at - short.snapshot_at == timedelta(hours=48)
    place.hold(held.id, "A made-up lawsuit")
    place.mine.clear()
    assert place.clean_up().backups == 0
    done = place.clean_up(now=datetime.now(UTC) + timedelta(days=3))
    assert done.backups == 1
    assert done.pieces > 0
    assert {head.id for head in place.heads()} == {daily.id, held.id, newest.id}
    # The newest complete one stays, however old it is.
    place.clean_up(now=datetime.now(UTC) + timedelta(days=400))
    assert {head.id for head in place.heads()} == {held.id, newest.id}
    for head in (held, newest):
        assert try_out(settings.server, place, head).rows == head.rows
    place.let_go(held.id)
    place.clean_up(now=datetime.now(UTC) + timedelta(days=400))
    assert [head.id for head in place.heads()] == [newest.id]


def test_a_full_place_loses_its_oldest_expired_backup_first(
    settings: Settings, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings.server
    assert settings.server.backup
    place = place_of(settings, tmp_path)
    heads = [make(settings.server, place).head for _ in range(4)]
    held, oldest, second, newest = heads
    place.hold(held.id, "A made-up lawsuit")
    later = datetime.now(UTC) + timedelta(days=40)
    monkeypatch.setattr("nx_engine.core.backup_place.utc_now", lambda: later)
    room = threading.Event()
    add, remove = ObjectStore.add, Place.remove

    def full(self: ObjectStore, file: Path, digest: str) -> None:
        if "/pieces/" in self._prefix and not room.is_set():
            raise StorageFullError
        add(self, file, digest)

    removed: list[str] = []

    def note(self: Place, backups: Any) -> Any:
        gone = list(backups)
        removed.extend(head.id for head in gone)
        room.set()
        return remove(self, gone)

    monkeypatch.setattr(ObjectStore, "add", full)
    monkeypatch.setattr(Place, "remove", note)
    store(b"something new", "new")
    fifth = make(settings.server, place).head
    assert removed == [oldest.id]
    assert try_out(settings.server, place, fifth).rows == fifth.rows
    # When nothing may go, nothing goes, and the backup says so.
    remove(place, [second])
    room.clear()
    store(b"something newer", "newer")
    place.hold(newest.id, "The same lawsuit")
    monkeypatch.setattr("nx_engine.core.backup_place.utc_now", lambda: datetime.now(UTC))
    with pytest.raises(BackupPlaceFullError):
        make(settings.server, place)
    assert {head.id for head in place.heads()} == {held.id, newest.id, fifth.id}


# --- When, and what is wrong -----------------------------------------------------------------------------------------------


def _pretend(kind: str, state: JobState, at: datetime, **values: Any) -> None:
    """Add a job that ended at some time."""
    with db.session() as session:
        session.add(
            JobRow(
                id=new_id(),
                kind=kind,
                title=kind,
                payload={},
                state=state,
                attempt=1,
                interruptions=0,
                failures=0,
                seconds=1.0,
                created_at=at,
                changed_at=at,
                finished_at=at if state in jobs.FINAL else None,
                **values,
            )
        )


def _stop_the_clock() -> None:
    """Let only the test itself ask what is due."""
    watch = host.current()._backups
    assert watch
    watch.stop()


def _codes(now: datetime) -> list[str]:
    return [problem.code for problem in backup_watch.status(now).problems]


def test_late_and_failed_backups_raise_an_alert(settings: Settings, client: TestClient) -> None:
    now = datetime.now(UTC)
    assert _codes(now) == []  # A new server has an hour for its first backup.
    assert _codes(now + timedelta(hours=1, minutes=1)) == ["core.backup_late"]
    _pretend(
        BACKUP,
        JobState.SUCCEEDED,
        now + timedelta(hours=1),
        result={"snapshot_at": now.isoformat()},
    )
    assert _codes(now + timedelta(minutes=59)) == []
    reason = {"code": "core.backup_place_full", "reason": "The place is full.", "next_step": "Go."}
    _pretend(BACKUP, JobState.FAILED, now + timedelta(hours=2), **reason)
    assert _codes(now + timedelta(minutes=59)) == ["core.backup_failed"]
    assert _codes(now + timedelta(hours=2)) == ["core.backup_late", "core.backup_failed"]
    long_ago = now + timedelta(days=36)
    assert "core.backup_test_late" in _codes(long_ago)
    result = {"seconds": 5 * 3600.0}
    _pretend(TEST, JobState.SUCCEEDED, long_ago, result=result)
    assert _codes(long_ago)[-1] == "core.restore_too_slow"


def test_each_job_starts_when_it_is_due(
    settings: Settings, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stop_the_clock()
    monkeypatch.undo()
    started: list[str] = []
    monkeypatch.setattr(jobs, "submit", started.append)
    now = datetime.now(UTC)

    def due(after: timedelta) -> list[str]:
        started.clear()
        backup_watch._start_due(now + after)
        return started.copy()

    assert due(timedelta()) == ["core.backup"]
    _pretend(BACKUP, JobState.RUNNING, now)
    assert due(timedelta(days=1)) == []
    with db.session() as session:
        session.execute(
            sa.update(JobRow).values(
                state="succeeded", finished_at=now, result={"snapshot_at": now.isoformat()}
            )
        )
    # The first test follows the first backup.
    assert due(timedelta(minutes=29)) == ["core.backup_test"]
    assert due(timedelta(minutes=30)) == ["core.backup", "core.backup_test"]
    _pretend(TEST, JobState.SUCCEEDED, now, result={"seconds": 1.0})
    assert due(timedelta(minutes=1)) == []
    assert due(timedelta(days=30)) == ["core.backup", "core.backup_test"]
    # After damage, the test waits for the next backup. After any other error, for a day.
    _pretend(TEST, JobState.FAILED, now, code="core.backup_damaged")
    assert due(timedelta(minutes=1)) == []
    later = now + timedelta(minutes=5)
    _pretend(BACKUP, JobState.SUCCEEDED, later, result={"snapshot_at": now.isoformat()})
    assert due(timedelta(minutes=6)) == ["core.backup_test"]
    _pretend(TEST, JobState.FAILED, later, code="core.no_test_schema")
    assert due(timedelta(minutes=6)) == []
    assert due(timedelta(minutes=5, days=1)) == ["core.backup", "core.backup_test"]


def test_old_backups_do_not_fill_the_list_of_jobs(settings: Settings, client: TestClient) -> None:
    now = datetime.now(UTC)
    for number in range(15):
        _pretend(
            BACKUP,
            JobState.SUCCEEDED,
            now - timedelta(minutes=30 * (15 - number)),
            result={"snapshot_at": now.isoformat()},
        )
    _pretend(BACKUP, JobState.FAILED, now - timedelta(days=36))
    _pretend(BACKUP, JobState.FAILED, now - timedelta(days=1))
    _pretend("test.other", JobState.SUCCEEDED, now - timedelta(days=99))
    backup_watch._forget_old(now)
    with db.read_session() as session:
        rows = session.execute(
            sa.select(JobRow.kind, JobRow.state, sa.func.count()).group_by("kind", "state")
        )
        found = {(kind, state): count for kind, state, count in rows}
    assert found == {
        ("core.backup", "succeeded"): 10,
        ("core.backup", "failed"): 1,
        ("test.other", "succeeded"): 1,
    }


# --- After a restore -----------------------------------------------------------------------------------------------------


def wait_until_quiet() -> dict[tuple[str, str], int]:
    """Wait for the first test after a restore, and return how the jobs since then have ended."""
    end = time.monotonic() + 60
    while time.monotonic() < end:
        with db.read_session() as session:
            restored = session.scalars(sa.select(ServerRow.restored_at)).one()
            rows = session.execute(
                sa.select(JobRow.kind, JobRow.state, sa.func.count())
                .where(JobRow.created_at > restored, JobRow.kind.like("core.%"))
                .group_by(JobRow.kind, JobRow.state)
            )
            found = {(kind, state): count for kind, state, count in rows}
        if any(kind == TEST and state in jobs.FINAL for kind, state in found):
            return found
        host.current()._backups.wake()  # type: ignore[union-attr]
        time.sleep(0.2)
    raise AssertionError(found)


def test_a_restored_server_starts_no_work_until_an_admin_says_so(
    settings: Settings, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings.server
    long_ago = datetime.now(UTC) - timedelta(days=2)
    for kind in (BACKUP, TEST):
        _pretend(kind, JobState.SUCCEEDED, long_ago, result={"snapshot_at": long_ago.isoformat()})
    waiting = jobs.submit(TEST)
    # A job of a module that waited when the backup was made. The old server may do it as well.
    _pretend("hello.greet_all", JobState.QUEUED, datetime.now(UTC))
    jobs.wait(waiting, seconds=60)
    make(settings.server, place_of(settings, tmp_path))
    with another_cluster(settings, tmp_path) as other:
        restore(other, modules(other), "latest", prefix=settings.server.bucket.prefix)
        monkeypatch.undo()  # From here on, backups start by themselves, or should not.
        with running(other) as restored:
            assert jobs.on_hold()
            status = restored.get(f"{API}/backups").json()
            assert [it["code"] for it in status["problems"]] == ["core.on_hold"]
            assert status["restored_from"]
            made = restored.post(f"{API}/backups").json()
            host.current()._backups.look()  # type: ignore[union-attr]
            threading.Event().wait(1)
            assert jobs.get(made["id"]).state is JobState.QUEUED
            assert restored.post(f"{API}/start-work").status_code == 204
            assert jobs.wait(made["id"], seconds=60).state is JobState.SUCCEEDED
            assert not jobs.on_hold()
            # The tests and backups of the old server say nothing about those of this one, which come one by one.
            assert wait_until_quiet() == {(BACKUP, "succeeded"): 1, (TEST, "succeeded"): 1}
            status = restored.get(f"{API}/backups").json()
            assert (status["on_hold_since"], status["problems"]) == (None, [])
        with running(other):
            assert not jobs.on_hold()


def test_an_admin_can_end_the_hold_with_a_command(
    settings: Settings, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings.server
    make(settings.server, place_of(settings, tmp_path))
    with another_cluster(settings, tmp_path) as other:
        restore(other, modules(other), "latest", prefix=settings.server.bucket.prefix)
        monkeypatch.setattr("nx_engine.core.server_settings.read", lambda _environment: other)
        with running(other) as restored:
            assert jobs.on_hold()
            assert main(["--mode", "server", "--start-work"]) == 0
            host.current()._backups.look()  # type: ignore[union-attr]
            assert not jobs.on_hold()
            report = restored.get(f"{API}/backups").json()["restore_report"]
            assert "Data lost: 0 h 0 min" in report


# --- The routes ---------------------------------------------------------------------------------------------------------------


def test_an_admin_can_look_and_hold(settings: Settings, client: TestClient, tmp_path: Path) -> None:
    assert settings.server
    head = make(settings.server, place_of(settings, tmp_path)).head
    [listed] = client.get(f"{API}/backups/stored").json()
    assert (listed["id"], listed["can_open"], listed["hold_reason"]) == (head.id, True, None)
    held = client.put(f"{API}/backups/{head.id}/hold", json={"reason": "A made-up lawsuit"})
    assert held.status_code == 204
    [listed] = client.get(f"{API}/backups/stored").json()
    assert listed["hold_reason"] == "A made-up lawsuit"
    assert client.delete(f"{API}/backups/{head.id}/hold").status_code == 204
    [listed] = client.get(f"{API}/backups/stored").json()
    assert listed["hold_reason"] is None
    nobody = client.put(f"{API}/backups/{uuid.uuid4()}/hold", json={"reason": "No such backup"})
    assert (nobody.status_code, nobody.json()["code"]) == (404, "core.backup_not_found")


def test_without_a_place_the_server_says_that_there_are_no_backups(settings: Settings) -> None:
    assert settings.server
    settings = replace(settings, server=replace(settings.server, backup=None))
    server.migrate(settings, modules(settings))
    with running(settings) as client:
        status = client.get(f"{API}/backups").json()
        assert (status["is_on"], status["problems"][0]["code"]) == (False, "core.backups_off")
        refused = client.post(f"{API}/backups")
        assert (refused.status_code, refused.json()["code"]) == (409, "core.backups_off")


def test_a_user_who_may_make_no_schema_learns_what_to_do(
    settings: Settings, client: TestClient, tmp_path: Path, empty_postgres: str
) -> None:
    assert settings.server
    place = place_of(settings, tmp_path)
    head = make(settings.server, place).head
    database = settings.server.database
    role = f"reader_{database.name[-12:]}"
    poor = replace(settings.server, database=replace(database, user=role, password="made-up"))
    engine = sa.create_engine(empty_postgres, poolclass=sa.NullPool)
    with engine.begin() as admin:
        admin.execute(sa.text(f"CREATE ROLE {role} LOGIN PASSWORD 'made-up'"))
    try:
        with pytest.raises(NoRoomToTryError, match="allowed to make a schema") as refused:
            try_out(poor, place, head)
    finally:
        with engine.begin() as admin:
            admin.execute(sa.text(f"DROP ROLE {role}"))
    wanted = f'GRANT CREATE ON DATABASE {quoted(database.name)} TO "{role}"'
    assert wanted in refused.value.next_step


def test_other_jobs_never_get_the_keys(settings: Settings) -> None:
    for_jobs = settings.for_jobs()
    assert for_jobs.server
    assert for_jobs.server.backup is None
    assert for_jobs.server.database.password == ""
    assert KEY not in repr(settings)
    assert ServerRow.__tablename__ == "core_server"

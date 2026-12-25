"""The file store, in a folder and in S3-compatible object storage."""

import errno
import hashlib
import io
import random
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, BinaryIO

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from nx_engine.core import artifacts, bridge, db, disks, host
from nx_engine.core.artifacts import FileState, FolderStore, Store
from nx_engine.core.errors import InvalidError
from nx_engine.core.models import FileRow, FileUseRow
from nx_engine.core.object_storage import ObjectStore
from nx_engine.core.types import utc_now

LATER = utc_now() + timedelta(days=8)


@pytest.fixture(scope="session")
def s3() -> Iterator[Any]:
    """A client for an S3-compatible server on this computer. It keeps everything in memory."""
    from botocore.config import Config
    from botocore.session import get_session
    from moto.server import ThreadedMotoServer

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host_name, port = server.get_host_and_port()
    client = get_session().create_client(
        "s3",
        region_name="us-east-1",
        endpoint_url=f"http://{host_name}:{port}",
        aws_access_key_id="made-up",
        aws_secret_access_key="made-up",
        # moto sometimes answers "500, I/O operation on closed file" when two threads replace the same file.
        config=Config(retries={"total_max_attempts": 10, "mode": "standard"}),
    )
    client.create_bucket(Bucket="files")
    yield client
    server.stop()


@pytest.fixture(params=["folder", "s3"])
def store(request: pytest.FixtureRequest, workspace: db.Database) -> Store:
    """The store of the open workspace. Each test runs on both kinds."""
    here = host.workspace()
    chosen: Store = FolderStore(here.artifacts)
    if request.param == "s3":
        chosen = ObjectStore(request.getfixturevalue("s3"), "files", here.id)
    artifacts.open_store(chosen, here.temp / "incoming")
    return chosen


def put(content: bytes, kind: str = "documents") -> str:
    return artifacts.put(io.BytesIO(content), kind)


def read(digest: str) -> bytes:
    with artifacts.open(digest) as file:
        return file.read()


def damage(store: Store, digest: str) -> None:
    """Change one byte of the stored content."""
    if isinstance(store, FolderStore):
        file = store.path(digest)
        content = bytearray(file.read_bytes())
        content[len(content) // 2] ^= 1
        file.write_bytes(content)
    else:
        assert isinstance(store, ObjectStore)
        with store.open(digest) as opened:
            content = bytearray(opened.read())
        content[len(content) // 2] ^= 1
        store._client.put_object(**store._where(digest), Body=bytes(content))


def test_the_same_content_is_stored_once(store: Store) -> None:
    content = random.Random(1).randbytes(3_000_000)
    first = put(content)
    assert first == hashlib.sha256(content).hexdigest()
    assert put(content, "datasets") == first
    assert [digest for digest, _ in store.listed()] == [first]
    assert read(first) == content
    [space] = artifacts.space()
    assert (space.kind, space.files, space.size) == ("documents", 1, 3_000_000)


def test_a_file_can_be_read_from_any_place(store: Store) -> None:
    content = random.Random(2).randbytes(3_000_000)
    with artifacts.open(put(content)) as file:
        file.seek(2_500_000)
        assert file.read(10) == content[2_500_000:2_500_010]
        file.seek(-5, io.SEEK_END)
        assert file.read() == content[-5:]
        file.seek(7)
        assert file.read(3) == content[7:10]


def test_what_encrypts_the_files_of_one_workspace_is_not_used_in_the_next(store: Store) -> None:
    class Unwanted:
        def writer(self, target: BinaryIO) -> Any:
            raise AssertionError("this cipher belongs to another workspace")

        reader = writer

    artifacts.use_cipher(Unwanted())  # type: ignore[arg-type]
    artifacts.open_store(store, host.workspace().temp / "incoming")
    digest = artifacts.put(io.BytesIO(b"made up"), "documents")
    with artifacts.open(digest) as opened:
        assert opened.read() == b"made up"


def test_an_empty_file(store: Store) -> None:
    assert read(put(b"")) == b""


def test_one_changed_byte_is_found_and_names_who_uses_the_file(store: Store) -> None:
    digest = put(b"x" * 1000)
    artifacts.use(digest, "sources.document", "1", label="Handbook.pdf")
    artifacts.use(digest, "datasets.version", "2", label="Claims, version 3")
    artifacts.verify(digest)
    damage(store, digest)
    with pytest.raises(artifacts.FileChangedError) as error:
        artifacts.verify(digest)
    assert "Handbook.pdf, Claims, version 3" in error.value.detail
    [problem] = artifacts.problems()
    assert problem.state is FileState.CHANGED
    assert {use.label for use in problem.uses} == {"Handbook.pdf", "Claims, version 3"}
    # Importing the same file again repairs it.
    assert put(b"x" * 1000) == digest
    artifacts.verify(digest)
    assert artifacts.problems() == []


def test_a_file_deleted_by_hand_is_shown_as_missing_with_the_way_back(
    store: Store, client: TestClient
) -> None:
    digest = put(b"content")
    artifacts.use(digest, "sources.document", "1", label="Handbook.pdf")
    store.delete(digest)
    assert artifacts.look_for_missing() == 1
    [problem] = client.get("/api/v1/core/files/problems").json()
    assert problem["state"] == "missing"
    assert problem["used_by"][0]["label"] == "Handbook.pdf"
    with pytest.raises(artifacts.FileMissingError, match=r"Handbook\.pdf") as error:
        artifacts.open(digest)
    assert "Import it again" in error.value.next_step
    put(b"content")
    assert artifacts.look_for_missing() == 0
    assert artifacts.problems() == []


def test_a_clean_up_removes_only_what_nothing_uses(store: Store) -> None:
    used, released, never_used, new = put(b"1"), put(b"2"), put(b"3"), put(b"4")
    for number, digest in enumerate((used, released)):
        artifacts.use(digest, "datasets.version", str(number), label="v")
    assert artifacts.clean_up() == artifacts.CleanUp()  # nothing has waited for 7 days
    artifacts.release("datasets.version", "1")
    artifacts.use(new, "training.run", "9", label="run")
    assert artifacts.clean_up(now=LATER).files == 2
    assert {digest for digest, _ in store.listed()} == {used, new}
    assert not artifacts.exists(released)
    assert not artifacts.exists(never_used)


def test_a_file_stays_as_long_as_one_of_two_objects_uses_it(store: Store) -> None:
    digest = put(b"shared")
    artifacts.use(digest, "datasets.version", "1", label="a")
    artifacts.use(digest, "registry.version", "1", label="b")
    artifacts.release("datasets.version", "1")
    assert artifacts.clean_up(now=LATER).files == 0
    with pytest.raises(artifacts.FileInUseError, match="b"):
        artifacts.delete(digest)
    artifacts.release("registry.version", "1", digest)
    artifacts.delete(digest)
    assert not artifacts.exists(digest)


def test_a_clean_up_leaves_a_file_alone_while_a_job_reads_it(store: Store) -> None:
    content = b"y" * 5_000_000
    digest = put(content)
    with artifacts.open(digest) as file:
        start = file.read(10)
        assert artifacts.clean_up(now=LATER) == artifacts.CleanUp(kept_open=1)
        assert start + file.read() == content
    assert artifacts.clean_up(now=LATER).files == 1


def test_content_that_a_crash_left_without_a_record_goes_away(store: Store) -> None:
    here = host.workspace()
    lost = here.temp / "lost"
    lost.write_bytes(b"lost")
    digest = hashlib.sha256(b"lost").hexdigest()
    store.add(lost, digest)
    assert artifacts.clean_up().files == 0  # it could belong to a `put` that is still running
    assert artifacts.clean_up(now=LATER).files == 1
    assert not artifacts.exists(digest)


def test_two_threads_store_the_same_content_at_once(store: Store) -> None:
    content = random.Random(3).randbytes(2_000_000)
    together = threading.Barrier(6)
    found: list[str] = []

    def store_it() -> None:
        together.wait()
        found.append(put(content))

    threads = [threading.Thread(target=store_it) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert found == [hashlib.sha256(content).hexdigest()] * 6
    assert len(list(store.listed())) == 1
    assert read(found[0]) == content


def test_two_threads_use_the_same_file_at_once(store: Store) -> None:
    digest = put(b"x")
    together = threading.Barrier(6)
    failed: list[Exception] = []

    def use_it() -> None:
        together.wait()
        try:
            artifacts.use(digest, "tests.thing", "1", label="A thing")
        except Exception as problem:
            failed.append(problem)

    threads = [threading.Thread(target=use_it) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failed == []
    assert [it.label for it in artifacts.users(digest)] == ["A thing"]


def test_the_clean_up_leaves_a_file_with_a_use_whatever_the_mark_says(
    store: Store, workspace: db.Database
) -> None:
    digest = put(b"x")
    artifacts.use(digest, "tests.thing", "1", label="A thing")
    with workspace.session() as session:  # as if a release and a use had crossed
        session.execute(sa.update(FileRow).values(unused_since=LATER - timedelta(days=30)))
    assert artifacts.clean_up(now=LATER).files == 0
    artifacts.release("tests.thing", "1")
    assert artifacts.clean_up(now=LATER).files == 1


# --- What only a folder has ---


class FullDisk(io.BytesIO):
    def read(self, size: int | None = -1) -> bytes:
        if self.tell() >= 2_000_000:
            raise OSError(errno.ENOSPC, "No space left on device")
        return super().read(size)


def test_a_full_disk_leaves_nothing_behind_and_says_how_much_is_needed(
    workspace: db.Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = host.workspace()
    with pytest.raises(disks.DiskFullError):
        artifacts.put(FullDisk(b"z" * 5_000_000), "weights")
    assert list((here.temp / "incoming").iterdir()) == []
    assert artifacts.space() == []
    monkeypatch.setattr(disks, "free_bytes", lambda _folder: 300_000_000)
    with pytest.raises(disks.DiskFullError, match=r"5\.2 GB are needed"):
        artifacts.put(io.BytesIO(b"z"), "weights", size=5_000_000_000)


def test_a_name_that_a_system_forbids_is_kept_in_the_database_only(workspace: db.Database) -> None:
    names = ["CON", "a:b?.pdf", "tab\there", "x" * 300, "Größe/..", "same.PDF", "same.pdf"]
    for number, name in enumerate(names):
        digest = put(f"content {number}".encode())
        artifacts.use(digest, "sources.document", str(number), label=name, file_name=name)
        assert artifacts.users(digest)[0].file_name == name
    stored = [file.name for file in host.workspace().artifacts.rglob("*") if file.is_file()]
    assert len(stored) == len(names)
    assert all(len(name) == 64 and name == name.lower() for name in stored)


def test_a_stop_in_the_middle_leaves_no_file_that_looks_valid(tmp_path: Path) -> None:
    code = (
        "import io, os, sys\nfrom pathlib import Path\nfrom nx_engine.core import artifacts, db\n"
        "class Dies(io.BytesIO):\n"
        "    def read(self, size=-1):\n"
        "        if self.tell() > 3_000_000: os._exit(9)\n"
        "        return super().read(size)\n"
        "folder = Path(sys.argv[1])\n"
        "database = db.Database(folder / 'workspace.db'); database.migrate([]); db.use(database)\n"
        "artifacts.open_store(artifacts.FolderStore(folder / 'artifacts'), folder / 'incoming')\n"
        "artifacts.put(Dies(b'x' * 9_000_000), 'weights')\n"
    )
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=False)
    assert done.returncode == 9
    assert list(FolderStore(tmp_path / "artifacts").listed()) == []
    [half] = (tmp_path / "incoming").iterdir()  # emptied when the workspace opens the next time
    assert half.suffix == ".part"


def test_a_file_larger_than_the_memory_of_the_process(tmp_path: Path) -> None:
    script = Path(__file__).with_name("memory_reader.py")
    done = subprocess.run(
        [sys.executable, str(script), str(tmp_path)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(700 * 1024 * 1024)


class Backwards:
    """A made-up cipher, to test the place where a real one goes."""

    class _Writer(io.BytesIO):
        def __init__(self, target: BinaryIO) -> None:
            super().__init__()
            self._target = target

        def finish(self, name: str) -> None:
            self._target.write(bytes(255 - byte for byte in name.encode() + self.getvalue()))

    def writer(self, target: BinaryIO) -> _Writer:
        return self._Writer(target)

    def reader(self, source: BinaryIO, name: str) -> BinaryIO:
        with source:
            content = bytes(255 - byte for byte in source.read())
        assert content.startswith(name.encode())
        return io.BytesIO(content[len(name) :])

    def for_project(self, project_id: str) -> "Marked":
        return Marked(project_id.encode())


class Marked(Backwards):
    """Puts the name of the project before the content, in place of a key of its own."""

    def __init__(self, mark: bytes) -> None:
        self.mark = mark

    def writer(self, target: BinaryIO) -> Any:
        target.write(self.mark)
        return super().writer(target)

    def reader(self, source: BinaryIO, name: str) -> BinaryIO:
        assert source.read(len(self.mark)) == self.mark
        return super().reader(source, name)


def test_an_encrypted_store_keeps_the_digest_of_the_readable_content(
    workspace: db.Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(artifacts, "_cipher", Backwards())
    digest = put(b"a secret")
    assert digest == hashlib.sha256(b"a secret").hexdigest()
    raw = FolderStore(host.workspace().artifacts).path(digest).read_bytes()
    assert b"secret" not in raw
    assert read(digest) == b"a secret"
    artifacts.verify(digest)


# --- The files of each project, on a team server ------------------------------------------------------------------

ONE = "01900000-0000-7000-8000-000000000001"
TWO = "01900000-0000-7000-8000-000000000002"


@pytest.fixture
def separate(store: Store, monkeypatch: pytest.MonkeyPatch) -> Store:
    artifacts.open_store(store, host.workspace().temp / "incoming", is_separate=True)
    monkeypatch.setattr(artifacts, "_cipher", Backwards())
    return store


def names(store: Store) -> set[str]:
    return {name for name, _ in store.listed()}


def put_for(project_id: str | None, content: bytes) -> str:
    return artifacts.put(io.BytesIO(content), "documents", project_id=project_id)


def test_each_project_has_files_and_a_key_of_its_own(separate: Store) -> None:
    digest = put_for(ONE, b"a made-up claim")
    assert put_for(TWO, b"a made-up claim") == digest
    shared = put_for(None, b"a base model")
    assert names(separate) == {f"{ONE}/{digest}", f"{TWO}/{digest}", shared}
    for project_id in (ONE, TWO):
        with separate.open(f"{project_id}/{digest}") as raw:
            assert raw.read().startswith(project_id.encode())
        with artifacts.open(digest, project_id=project_id) as file:
            assert file.read() == b"a made-up claim"
    with artifacts.open(shared, project_id=ONE) as file:
        assert file.read() == b"a base model"

    # What happens in one project does not touch the other.
    artifacts.use(digest, "sources.document", "1", label="Handbook.pdf", project_id=ONE)
    artifacts.delete(digest, project_id=TWO)
    assert names(separate) == {f"{ONE}/{digest}", shared}
    assert artifacts.users(digest, project_id=ONE)[0].label == "Handbook.pdf"
    with pytest.raises(artifacts.FileInUseError):
        artifacts.delete(digest, project_id=ONE)


def test_no_question_about_one_file_reads_them_all(separate: Store, workspace: db.Database) -> None:
    """With 50,000 documents (NFR-8) that took up to 0.7 s, several times for each document that came in."""
    if workspace.engine.dialect.name != "sqlite":
        pytest.skip("not run: a small table is always read as a whole in PostgreSQL")
    asked: list[tuple[str, Any]] = []
    sa.event.listen(
        workspace.engine, "before_cursor_execute", lambda *given: asked.append((given[2], given[3]))
    )
    for project_id in (ONE, None):
        digest = put_for(project_id, b"a made-up claim")
        artifacts.use(digest, "sources.document", "1", label="Handbook.pdf", project_id=project_id)
        assert read(digest)
        assert artifacts.users(digest)
        artifacts.release("sources.document", "1")
        artifacts.delete(digest)
    # The tidying up in the background is about all files, so it may read them all.
    looked = [(q, given) for q, given in asked if "core_file" in q and "digest = ?" in q]
    assert len(looked) > 5
    with workspace.engine.connect() as connection:
        for question, given in looked:
            plan = connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {question}", given)
            assert not [step for *_, step in plan if step.startswith("SCAN")], question


def test_a_project_that_uses_the_file_of_another_one_gets_a_copy(separate: Store) -> None:
    digest = put_for(ONE, b"the same document in two projects")
    artifacts.use(digest, "sources.document", "1", label="In one", project_id=ONE)
    artifacts.use(digest, "sources.document", "2", label="In two", project_id=TWO)
    assert names(separate) == {f"{ONE}/{digest}", f"{TWO}/{digest}"}
    artifacts.release("sources.document", "1")
    assert artifacts.clean_up(now=LATER).files == 1
    assert names(separate) == {f"{TWO}/{digest}"}
    assert read(digest) == b"the same document in two projects"
    # A file for everybody stays one file, however many projects use it.
    base = put_for(None, b"a base model")
    artifacts.use(base, "training.run", "3", label="A run", project_id=ONE)
    artifacts.use(base, "training.run", "4", label="A run", project_id=TWO)
    assert base in names(separate)
    assert len(artifacts.users(base)) == 2


def test_deleting_removes_each_copy_that_nothing_uses(separate: Store) -> None:
    digest = put_for(ONE, b"a document that both have")
    put_for(TWO, b"a document that both have")
    artifacts.use(digest, "sources.document", "1", label="Handbook.pdf", project_id=ONE)
    with artifacts.working_for(TWO):
        artifacts.delete(digest)
    assert names(separate) == {f"{ONE}/{digest}"}
    # Whoever does not say the project gets the same: the unused copy goes, the used one stays.
    put_for(TWO, b"a document that both have")
    artifacts.delete(digest)
    assert names(separate) == {f"{ONE}/{digest}"}
    with pytest.raises(artifacts.FileInUseError):
        artifacts.delete(digest)
    artifacts.delete(
        digest, project_id=TWO
    )  # there is nothing of this project, and that is no error
    assert names(separate) == {f"{ONE}/{digest}"}


def test_a_job_stores_for_its_project(separate: Store) -> None:
    with artifacts.working_for(ONE):
        digest = put(b"from a job")
        with artifacts.working_for(None):
            shared = put(b"from the server")
    assert names(separate) == {f"{ONE}/{digest}", shared}


def test_a_missing_or_damaged_file_of_one_project_is_named(separate: Store) -> None:
    digest = put_for(ONE, b"x" * 1000)
    put_for(TWO, b"x" * 1000)
    artifacts.use(digest, "sources.document", "1", label="Handbook.pdf", project_id=ONE)
    damage(separate, f"{ONE}/{digest}")
    with pytest.raises(artifacts.FileChangedError, match=r"Handbook\.pdf"):
        artifacts.verify(digest, project_id=ONE)
    separate.delete(f"{ONE}/{digest}")
    assert artifacts.look_for_missing() == 1
    [problem] = artifacts.problems()
    assert [it.label for it in problem.uses] == ["Handbook.pdf"]
    artifacts.verify(digest, project_id=TWO)


def test_only_the_id_of_a_project_becomes_the_name_of_a_folder(separate: Store) -> None:
    with pytest.raises(ValueError, match="not the ID of a project"):
        put_for("../../somewhere", b"x")


def test_what_others_keep_in_the_same_bucket_is_not_ours(s3: Any, workspace: db.Database) -> None:
    ours = ObjectStore(s3, "files", "ours")
    digest = "ab" * 32
    for key in (
        f"ours/{digest[:2]}/{digest}",
        f"ours/{ONE}/{digest[:2]}/{digest}",
        f"ours/backups/pieces/{digest[:2]}/{digest}",
        f"ours/reports/{digest[:2]}/{digest}",
        "ours/readme.txt",
    ):
        s3.put_object(Bucket="files", Key=key, Body=b"x")
    assert names(ours) == {digest, f"{ONE}/{digest}"}


@pytest.mark.parametrize("where", ["sqlite", "postgresql"])
def test_an_older_database_keeps_its_files_and_who_uses_them(
    where: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    if where == "sqlite":
        database = db.Database(tmp_path / "old.db")
    else:
        database = db.Database(sa.make_url(request.getfixturevalue("empty_postgres")))
    digest = "cd" * 32
    with database.engine.connect().execution_options(nx_write=True) as connection:
        db.make_tables({"core": ["core_0007"]}, connection)
        connection.execute(
            sa.text(
                "INSERT INTO core_files (digest, kind, size, stored_at, state) "
                "VALUES (:digest, 'documents', 7, '2026-12-01 09:00:00', 'ok')"
            ),
            {"digest": digest},
        )
        connection.execute(
            sa.text(
                "INSERT INTO core_file_uses (digest, object_type, object_id, label, since) "
                "VALUES (:digest, 'sources.document', '1', 'Handbook.pdf', '2026-12-01 09:00:00')"
            ),
            {"digest": digest},
        )
        connection.commit()
    database.migrate(())
    with database.read_session() as session:
        [file] = session.scalars(sa.select(FileRow))
        assert (file.project_id, file.digest, file.size) == ("shared", digest, 7)
        [use] = session.scalars(sa.select(FileUseRow))
        assert (use.project_id, use.label) == ("shared", "Handbook.pdf")
    with database.session() as session:
        session.execute(sa.delete(FileRow))
    with database.read_session() as session:
        assert list(session.scalars(sa.select(FileUseRow))) == [], "the key still leads there"
    database.close()


def test_wrong_input_is_refused(workspace: db.Database) -> None:
    with pytest.raises(ValueError, match="kind"):
        put(b"x", "../weights")
    for wrong in ("../../etc/passwd", "ab", "A" * 64):
        with pytest.raises(InvalidError):
            artifacts.open(wrong)
    with pytest.raises(artifacts.FileMissingError):
        artifacts.use("0" * 64, "a.b", "1", label="x")


def test_an_error_keeps_its_kind_on_the_way_through_the_pipe() -> None:
    error = artifacts.FileChangedError("0" * 64, (artifacts.FileUse("a.b", "1", "Handbook"),))
    back = bridge.unpack_error(bridge.unpack(bridge.pack(bridge.pack_error(error))))
    assert isinstance(back, artifacts.FileChangedError)
    assert back.detail == error.detail
    assert back.next_step == error.next_step
    assert back.uses == error.uses


def test_the_space_report(workspace: db.Database, client: TestClient) -> None:
    artifacts.use(put(b"x" * 100, "weights"), "registry.version", "1", label="v1")
    put(b"y" * 30, "weights")
    put(b"z", "datasets")
    assert client.get("/api/v1/core/files/space").json() == [
        {"kind": "weights", "files": 2, "size_bytes": "130", "unused_bytes": "30"},
        {"kind": "datasets", "files": 1, "size_bytes": "1", "unused_bytes": "1"},
    ]

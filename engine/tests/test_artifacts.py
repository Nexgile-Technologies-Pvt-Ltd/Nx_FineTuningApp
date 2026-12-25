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
from fastapi.testclient import TestClient
from nx_engine.core import artifacts, bridge, db, disks, host
from nx_engine.core.artifacts import FileState, FolderStore, Store
from nx_engine.core.errors import InvalidError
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

"""The storage of a team server in Azure. Needs Azurite, the test server of Microsoft (MIT):

docker run --rm -p 10000:10000 mcr.microsoft.com/azure-storage/azurite azurite-blob --blobHost 0.0.0.0

and `NX_TEST_AZURITE_URL=http://127.0.0.1:10000/devstoreaccount1`.
"""

from __future__ import annotations

import hashlib
import os
import random
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from nx_engine.core import outside
from nx_engine.core.object_storage import RemoteStore, StorageUnreachableError, open_bucket
from nx_engine.core.settings import Bucket, DatabaseServer, ServerSettings

URL = os.environ.get("NX_TEST_AZURITE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="NX_TEST_AZURITE_URL is not set")

# The same for everybody: https://learn.microsoft.com/azure/storage/common/storage-connect-azurite
ACCOUNT = "devstoreaccount1"
KEY = "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="


@pytest.fixture
def server() -> ServerSettings:
    from azure.core.credentials import AzureNamedKeyCredential
    from azure.storage.blob import ContainerClient

    name = f"files-{uuid.uuid4().hex[:8]}"
    ContainerClient(URL, name, credential=AzureNamedKeyCredential(ACCOUNT, KEY)).create_container()
    bucket = Bucket(
        name, "azure", prefix="team/nx", endpoint=URL, access_key=ACCOUNT, secret_key=KEY
    )
    return ServerSettings("team/nx", DatabaseServer("localhost", "nx", "nx", "made-up"), bucket)


@pytest.fixture
def store(server: ServerSettings) -> RemoteStore:
    return open_bucket(server)


def add(store: RemoteStore, content: bytes, folder: Path) -> str:
    digest = hashlib.sha256(content).hexdigest()
    file = folder / digest
    file.write_bytes(content)
    store.add(file, digest)
    assert not file.exists()
    return digest


def test_a_file_goes_there_and_back(store: RemoteStore, tmp_path: Path) -> None:
    store.check()
    store.try_out()
    content = random.Random(1).randbytes(70 * 1024 * 1024)  # more than one request takes
    digest = add(store, content, tmp_path)
    assert store.size(digest) == len(content)
    with store.open(digest) as file:
        assert hashlib.sha256(file.read()).hexdigest() == digest
        file.seek(-10, 2)
        assert file.read() == content[-10:]
        file.seek(40_000_000)
        assert file.read(100) == content[40_000_000:40_000_100]
    [(found, added_at)] = store.listed()
    assert (found, added_at.tzinfo is not None) == (digest, True)


def test_a_file_that_is_not_there(store: RemoteStore) -> None:
    nothing = "0" * 64
    assert store.size(nothing) is None
    store.delete(nothing)
    with pytest.raises(FileNotFoundError):
        store.open(nothing)


def test_many_files_and_only_the_own_ones(server: ServerSettings, tmp_path: Path) -> None:
    other = open_bucket(replace(server, bucket=replace(server.bucket, prefix="team/other")))
    add(other, b"not mine", tmp_path)
    store = open_bucket(server)
    mine = {add(store, str(number).encode(), tmp_path) for number in range(12)}
    assert {digest for digest, _ in store.listed()} == mine
    for digest in mine:
        store.delete(digest)
    assert not list(store.listed())
    assert len(list(other.listed())) == 1


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"name": "nowhere"}, "it has no container “nowhere”"),
        ({"secret_key": KEY.replace("Eby8", "AAAA")}, "it refuses the request"),
        ({"endpoint": "http://127.0.0.1:9/devstoreaccount1"}, "no answer"),
        ({"access_key": None, "secret_key": None}, "no keys are set"),
    ],
)
def test_the_reason_is_named(
    changes: dict[str, str | None], reason: str, server: ServerSettings
) -> None:
    store = open_bucket(replace(server, bucket=replace(server.bucket, **changes)))  # type: ignore[arg-type]
    with pytest.raises(StorageUnreachableError, match=reason):
        store.check()


def test_each_connection_is_declared(server: ServerSettings, tmp_path: Path) -> None:
    declared: list[str] = []

    @contextmanager
    def permit(host: str) -> Iterator[None]:
        declared.append(host)
        yield

    outside.use_permit(permit)
    try:
        open_bucket(server).try_out()
        assert set(declared) == {"127.0.0.1"}
        without = replace(server.bucket, access_key=None, secret_key=None)
        with pytest.raises(StorageUnreachableError):
            open_bucket(replace(server, bucket=without)).check()
        assert set(declared) == {"127.0.0.1", "login.microsoftonline.com"}
    finally:
        outside.use_permit(None)

"""The key of a team server, its secrets and its files (#192). A pod has no keyring."""

from __future__ import annotations

import base64
import io
import json
import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.security import (
    THE_APP,
    AuditFilter,
    EncryptionMissingError,
    SecretStoreState,
    SecretStoreUnavailableError,
)
from nx_engine.core import artifacts, db, host, server
from nx_engine.core.api import create_app
from nx_engine.core.modules import enabled_modules
from nx_engine.core.settings import Bucket, DatabaseServer, ServerSettings, Settings
from nx_engine.modules.security import service as security_service
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.encryption import server_key
from nx_engine.modules.security.encryption.files import is_encrypted
from nx_engine.modules.security.encryption.keys import WorkspaceKey
from nx_engine.modules.security.encryption.server_key import ServerKeyError, open_key
from nx_engine.modules.security.models import SecretRow, ServerSecretRow, Sessions, SettingRow
from nx_engine.modules.security.secret_store.listed import DatabaseList
from nx_engine.modules.security.secret_store.masking import Masker
from nx_engine.modules.security.secret_store.server import NoServerStore, ServerStore
from nx_engine.modules.security.secret_store.service import SecretService
from nx_engine.modules.security.tests.contract_suite import SecretsSuite
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import PLAYED

OLD, NEW, OTHER = (bytes([n]) * 32 for n in (1, 2, 3))
VALUE = "made-up value of a password"


@pytest.fixture
def audit(sessions: Sessions) -> AuditService:
    return AuditService(sessions, lambda: THE_APP)


def write(folder: Path, *keys: bytes) -> None:
    folder.mkdir(exist_ok=True)
    text = "".join(f"{base64.b64encode(key).decode()}\n" for key in keys)
    (folder / server_key.NAME).write_text(text, "utf-8")


# -- the file ------------------------------------------------------------------------------------ #


def test_the_file_with_the_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(server_key.FOLDER, str(tmp_path))
    assert server_key.from_file() == ()
    write(tmp_path, NEW, OLD)
    assert server_key.from_file() == [NEW, OLD]
    for text in ("no key", base64.b64encode(b"too short").decode(), "ü" * 44):
        (tmp_path / server_key.NAME).write_text(text, "utf-8")
        with pytest.raises(ServerKeyError) as refused:
            server_key.from_file()
        assert text not in str(refused.value), "the message does not repeat what may be a key"


def test_the_first_start_makes_the_key_of_the_server(
    sessions: Sessions, audit: AuditService
) -> None:
    assert open_key(sessions, audit, ()) is None
    key = open_key(sessions, audit, [OLD])
    again = open_key(sessions, audit, [OLD])
    assert key and again and key.to_text() == again.to_text()
    with sessions.read_session() as session:
        saved = " ".join(session.scalars(sa.select(SettingRow.value)))
    for secret in (key.to_text(), OLD.hex(), base64.b64encode(OLD).decode()):
        assert secret not in saved
    made = audit.search(AuditFilter(action="security.server_key_made")).entries
    assert len(made) == 1


def test_the_admin_replaces_the_key(sessions: Sessions, audit: AuditService) -> None:
    key = open_key(sessions, audit, [OLD])
    replaced = open_key(sessions, audit, [NEW, OLD])
    only_new = open_key(sessions, audit, [NEW])
    assert key and replaced and only_new
    assert key.to_text() == replaced.to_text() == only_new.to_text(), "nothing is encrypted again"
    with pytest.raises(ServerKeyError):
        open_key(sessions, audit, [OLD])
    noted = audit.search(AuditFilter(action="security.server_key_locked_again")).entries
    assert len(noted) == 1


@pytest.mark.parametrize("given", [[], [OTHER]], ids=["gone", "of_another_server"])
def test_a_server_without_its_key_does_not_start(
    sessions: Sessions, audit: AuditService, given: Sequence[bytes]
) -> None:
    open_key(sessions, audit, [OLD])
    with pytest.raises(ServerKeyError) as refused:
        open_key(sessions, audit, given)
    assert refused.value.next_step
    assert open_key(sessions, audit, [OLD])


def test_a_changed_lock_is_refused(sessions: Sessions, audit: AuditService) -> None:
    open_key(sessions, audit, [OLD])
    with sessions.session() as session:
        row = session.scalars(sa.select(SettingRow).where(SettingRow.name == "server.key")).one()
        locked = json.loads(row.value)
        row.value = json.dumps(locked | {"box": "00" * (len(locked["box"]) // 2)})
    with pytest.raises(ServerKeyError):
        open_key(sessions, audit, [OLD])


# -- the store ------------------------------------------------------------------------------------- #


class CloseableStore(ServerStore):
    """Tests say when it does not work. The real one always works while the database does."""

    state = SecretStoreState.READY


class TestSecretsOfAServer(SecretsSuite):
    @pytest.fixture
    def secrets(self, sessions: Sessions, audit: AuditService) -> SecretService:
        store = ServerStore(sessions, WorkspaceKey.new())
        return SecretService(
            workspace_id="ws-1",
            store=store,
            listed=DatabaseList(sessions),
            audit=audit,
            masker=Masker(),
        )

    @pytest.fixture
    def lock(self) -> Callable[[], None]:
        pytest.skip("the store of a server is always open while the server runs")

    @pytest.fixture
    def remove_store(self, secrets: SecretService) -> Callable[[], None]:
        return lambda: setattr(secrets, "_store", NoServerStore())

    @pytest.fixture
    def lose(self, sessions: Sessions) -> Callable[[str], None]:
        def lose(name: str) -> None:
            with sessions.session() as session:
                session.execute(sa.delete(ServerSecretRow))

        return lose


def test_one_secret_cannot_take_the_place_of_another(sessions: Sessions) -> None:
    store = ServerStore(sessions, WorkspaceKey.new())
    store.write("one", VALUE)
    store.write("two", "another value")
    assert store.read("one") == VALUE
    with sessions.session() as session:
        one = session.get_one(ServerSecretRow, "one")
        assert VALUE.encode() not in one.box
        session.get_one(ServerSecretRow, "two").box = one.box
    with pytest.raises(SecretStoreUnavailableError):
        store.read("two")
    with pytest.raises(SecretStoreUnavailableError):
        ServerStore(sessions, WorkspaceKey.new()).read("one")


def test_a_server_without_a_key_says_what_to_do() -> None:
    store = NoServerStore()
    status = store.status()
    assert status.state is SecretStoreState.UNAVAILABLE
    assert status.next_step and server_key.MAKE_ONE in status.next_step
    for act in (lambda: store.read("one"), lambda: store.write("one", "x"), store.unlock):
        with pytest.raises(SecretStoreUnavailableError):
            act()


# -- a real server, on PostgreSQL and object storage ------------------------------------------------- #


@pytest.fixture(scope="module")
def storage() -> Iterator[int]:
    from botocore.session import get_session
    from moto.server import ThreadedMotoServer

    stand_in = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    stand_in.start()
    _, port = stand_in.get_host_and_port()
    client = get_session().create_client(
        "s3", region_name="us-east-1", endpoint_url=f"http://127.0.0.1:{port}",
        aws_access_key_id="made-up", aws_secret_access_key="made-up",
    )  # fmt: skip
    client.create_bucket(Bucket="files")
    yield port
    stand_in.stop()


@pytest.fixture
def real(
    empty_postgres: str, storage: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Settings:
    monkeypatch.setenv(server_key.FOLDER, str(tmp_path / "secrets"))
    address = sa.make_url(with_a_user_of_its_own(empty_postgres))
    installation = f"tests/{address.database}"
    settings = Settings(
        data_dir=tmp_path / "data",
        token="a made-up token with more than 32 characters",
        allow_fakes=True,
        disable_modules=PLAYED - {"security"},
        server=ServerSettings(
            installation=installation,
            database=DatabaseServer(
                host=address.host or "127.0.0.1", port=address.port or 5432,
                name=address.database or "", user=address.username or "",
                password=str(address.password), encrypted=False,
            ),
            bucket=Bucket(
                name="files", prefix=installation, endpoint=f"http://127.0.0.1:{storage}",
                access_key="made-up", secret_key="made-up",
            ),
        ),
    )  # fmt: skip
    server.migrate(
        settings, list(enabled_modules(settings.enable_modules, settings.disable_modules))
    )
    return settings


@contextmanager
def running(settings: Settings) -> Iterator[security_service.SecurityService]:
    app = create_app(settings)
    signed_in = {"authorization": f"Bearer {settings.token}"}
    with TestClient(app, "http://nx.example.com", headers=signed_in) as client:
        assert client.get("/health/ready").status_code == 200, client.get("/health/ready").text
        yield security_service.for_workspace()


def as_stored(digest: str) -> bytes:
    here = artifacts._here()
    with here.store.open(digest) as file:
        return file.read()


def test_a_server_keeps_its_secrets_and_files_encrypted(real: Settings, tmp_path: Path) -> None:
    write(tmp_path / "secrets", OLD)
    with running(real) as security:
        assert security.secrets.status().state is SecretStoreState.READY
        security.secrets.put("llm/openai/api-key", VALUE)
        digest = artifacts.put(io.BytesIO(b"a made-up document"), "documents")
        stored = as_stored(digest)
        assert is_encrypted(stored) and b"made-up" not in stored
        target = io.BytesIO()
        writer = security.files.writer(target)
        writer.write(b"kept by a module")
        writer.finish("a file")
    write(tmp_path / "secrets", NEW, OLD)
    with running(replace(real, data_dir=tmp_path / "another pod")) as security:
        found = security.secrets.get("llm/openai/api-key")
        assert found.reveal() == VALUE
        with artifacts.open(digest) as file:
            assert file.read() == b"a made-up document"
        with security.files.reader(io.BytesIO(target.getvalue()), "a file") as source:
            assert source.read() == b"kept by a module"
        with db.read_session() as session:
            box = session.scalars(sa.select(ServerSecretRow.box)).one()
            row = session.scalars(sa.select(SecretRow)).one()
        assert VALUE.encode() not in box and VALUE not in repr(vars(row))


def test_a_server_without_a_key_refuses_secrets(real: Settings) -> None:
    with running(real) as security:
        with pytest.raises(SecretStoreUnavailableError):
            security.secrets.put("llm/openai/api-key", VALUE)
        with pytest.raises(EncryptionMissingError):
            _ = security.files


def test_a_key_that_comes_later_leaves_the_files_from_before_readable(
    real: Settings, tmp_path: Path
) -> None:
    with running(real):
        before = artifacts.put(io.BytesIO(b"from before the key"), "documents")
    write(tmp_path / "secrets", OLD)
    for _ in range(2):
        with running(real) as security:
            assert not security.encrypts_stored_files
            security.secrets.put("llm/openai/api-key", VALUE)
            after = artifacts.put(io.BytesIO(os.urandom(20)), "documents")
            assert not is_encrypted(as_stored(after)), "the console says so"
            with artifacts.open(before) as file:
                assert file.read() == b"from before the key"
            assert security.files


def test_a_server_whose_key_is_gone_does_not_start(real: Settings, tmp_path: Path) -> None:
    write(tmp_path / "secrets", OLD)
    with running(real) as security:
        assert security.is_encrypted
    (tmp_path / "secrets" / server_key.NAME).unlink()
    signed_in = {"authorization": f"Bearer {real.token}"}
    with TestClient(create_app(real), "http://nx.example.com", headers=signed_in) as client:
        assert client.get("/health/ready").status_code == 503
        assert host.current().workspace is None

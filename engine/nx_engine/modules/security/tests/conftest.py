from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa

from nx_engine.core import server as core_server
from nx_engine.core.db import Database
from nx_engine.core.modules import enabled_modules, read_module
from nx_engine.core.settings import Bucket, DatabaseServer, ServerSettings, Settings
from nx_engine.modules.security.encryption import server_key
from nx_engine.modules.security.tests.team_server import with_a_user_of_its_own
from nx_engine.testing import PLAYED


def open_workspace(path: Path) -> Database:
    """A workspace file with the tables of this module only, made by its migrations."""
    database = Database(path)
    database.migrate([read_module(Path(__file__).resolve().parents[1])])
    return database


@pytest.fixture
def workspace_file(tmp_path: Path) -> Path:
    return tmp_path / "Arbeitsbereich Größe" / "workspace.db"


@pytest.fixture
def sessions(workspace_file: Path) -> Iterator[Database]:
    database = open_workspace(workspace_file)
    yield database
    database.close()


# -- a real team server ------------------------------------------------------------------------------- #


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
    core_server.migrate(
        settings, list(enabled_modules(settings.enable_modules, settings.disable_modules))
    )
    return settings

"""Fixtures for the tests of every module. pytest loads this file by itself (see /conftest.py).

- `workspace`: an empty workspace with the tables of all enabled modules. `db.session()` works in it.
- `client`: an HTTP client for the API, already signed in, on that same workspace.
- `fakes`: a registry in which every other module is played by its stand-in.

`run_job("sources.read", {...})` runs the handler of a job right here, without a process of its own.
"""

from __future__ import annotations

import os
import pickle
import sqlite3
import tempfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient

from nx_engine.core import bridge, db, jobs, registry
from nx_engine.core.api import create_app
from nx_engine.core.ids import new_id
from nx_engine.core.modules import ModuleInfo, all_modules, enabled_modules
from nx_engine.core.settings import Settings

# Tests never touch the secret store of the computer, except those of `security` that say so.
os.environ.setdefault("NX_TEST_SECRET_STORE", "memory")

PLAYED = frozenset({"projects", "registry", "monitoring", "serving"})
"""Modules that only their own tests use for real. All other tests need the sample data of the stand-in."""
BASE_URL = "http://127.0.0.1:8000"
"""The engine answers only to this name, so give it to every `TestClient`."""


only_on_sqlite = pytest.mark.skipif(
    os.environ.get("NX_TEST_DATABASE") == "postgres",
    reason="It is about the database file on one computer. PostgreSQL has none",
)
"""For tests of what only the desktop has. Each other test also has to pass with `NX_TEST_DATABASE=postgres`."""


class JobInTest:
    """The `job` that a handler gets from `run_job()`. It keeps what the handler said."""

    def __init__(self, folder: Path, checkpoint: Any, project_id: str | None) -> None:
        self.id = new_id()
        self.project_id = project_id
        self.attempt = 1
        self.checkpoint = checkpoint
        self.folder = folder
        self.stopping = False
        self.steps: list[tuple[int, int | None, str | None]] = []

    def progress(self, done: int, total: int | None = None, note: str | None = None) -> None:
        self.steps.append((done, total, note))

    def save(self, checkpoint: Any) -> None:
        self.checkpoint = jobs.plain(checkpoint, "checkpoint")

    def in_engine[**Args, Result](
        self, function: Callable[Args, Result], *args: Args.args, **kwargs: Args.kwargs
    ) -> Result:
        bridge.pack((function, args, kwargs))  # what works here has to work from a process as well
        return function(*args, **kwargs)


def run_job(
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    checkpoint: Any = None,
    project_id: str | None = None,
) -> tuple[Any, JobInTest]:
    """Run the handler of a job in this process, and return its result and the job. Errors come out as they are.

    For quick tests of what a handler does. Try each kind at least once for real, with
    `jobs.wait(jobs.submit(...))`, because only then it has no database.
    """
    known = jobs.find_kind(kind)
    assert known, f"no handler for `{kind}` was imported"
    with tempfile.TemporaryDirectory() as folder:
        job = JobInTest(Path(folder), checkpoint, project_id)
        result = known.run(job, jobs.plain(payload or {}, "payload"))
    return jobs.plain(result, "result"), job


def _module_under_test(request: pytest.FixtureRequest) -> frozenset[str]:
    """Enable the module whose tests are running, even when its `module.toml` still hides it."""
    parts = Path(request.path).parts
    names = {module.name for module in all_modules()}
    if "modules" in parts:
        name = parts[parts.index("modules") + 1]
        return frozenset({name} & names)
    return frozenset()


@contextmanager
def new_postgres(template: str = "template1") -> Iterator[str]:
    """Make a PostgreSQL database, and give its address. Skips the test when there is no server.

    It is empty, or a copy of the database with the name `template`.
    """
    address = os.environ.get("NX_TEST_POSTGRES_URL")
    if not address:
        pytest.skip(
            "not run: needs PostgreSQL, see NX_TEST_POSTGRES_URL in docs/decisions/E01.4.md"
        )
    server = sa.create_engine(address, isolation_level="AUTOCOMMIT", poolclass=sa.NullPool)
    name = f"nx_test_{new_id().replace('-', '')}"
    with server.connect() as connection:
        connection.execute(sa.text(f'CREATE DATABASE "{name}" TEMPLATE "{template}"'))
    try:
        yield sa.make_url(address).set(database=name).render_as_string(hide_password=False)
    finally:
        with server.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))


@pytest.fixture
def empty_postgres() -> Iterator[str]:
    """The address of an empty PostgreSQL database. Skips the test when `NX_TEST_POSTGRES_URL` is not set."""
    with new_postgres() as address:
        yield address


@pytest.fixture(scope="session")
def _postgres_templates() -> Iterator[Callable[[Settings], str]]:
    """Makes all tables once for each choice of modules. A copy takes a tenth of the time of all migrations."""
    with ExitStack() as open_ones:

        def template(settings: Settings) -> str:
            enabled = list(enabled_modules(settings.enable_modules, settings.disable_modules))
            names = frozenset(module.name for module in enabled)
            if names not in made:
                address = sa.make_url(open_ones.enter_context(new_postgres()))
                database = db.Database(address)
                database.migrate(enabled)
                database.close()
                made[names] = str(address.database)
            return made[names]

        made: dict[frozenset[str], str] = {}
        yield template


@pytest.fixture(scope="session", autouse=True)
def _one_description_of_the_routes() -> Iterator[None]:
    """Apps with the same routes share the description of their API, which takes three seconds to make.

    A team server with sign-in reads it, and hundreds of tests start one. Each app still gets its own copy.
    """
    made: dict[tuple[object, ...], bytes] = {}
    describe = FastAPI.openapi

    def of_the_same_routes(self: FastAPI) -> dict[str, Any]:
        if self.openapi_schema is None:
            key = (
                self.title,
                *(
                    (
                        route.original_route.endpoint,
                        route.path_format,
                        str((route.methods, route.openapi_extra)),
                    )
                    for route in iter_route_contexts(self.routes)
                    if isinstance(route.original_route, APIRoute) and route.include_in_schema
                ),
            )
            if key not in made:
                made[key] = pickle.dumps(describe(self))
            self.openapi_schema = pickle.loads(made[key])  # noqa: S301 - from the line above
        return self.openapi_schema

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(FastAPI, "openapi", of_the_same_routes)
        yield


@pytest.fixture(scope="session", autouse=True)
def _sqlite_templates(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """The same for SQLite: a new file gets its tables from a copy, for each choice of modules.

    All migrations together need more than a second, and thousands of tests open a new workspace.
    """
    copies: dict[tuple[ModuleInfo, ...], Path] = {}
    migrate = db.Database.migrate

    def from_copy(self: db.Database, modules: Iterable[ModuleInfo]) -> None:
        wanted = tuple(modules)
        if self.file is None or not {*wanted} <= {*all_modules()} or _has_tables(self):
            migrate(self, wanted)
            return
        if wanted not in copies:
            copy = tmp_path_factory.mktemp("tables") / "copy.db"
            database = db.Database(copy)
            migrate(database, wanted)
            database.close()
            copies[wanted] = copy
        with closing(self.engine.raw_connection()) as connection:
            _copy_tables(copies[wanted], connection)
            # It does not know the copied triggers, so nobody else may get it.
            connection.invalidate()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db.Database, "migrate", from_copy)
        yield


def _has_tables(database: db.Database) -> bool:
    with database.engine.connect() as connection:
        return bool(connection.scalar(sa.text("SELECT count(*) FROM sqlite_master")))


def _copy_tables(copy: Path, connection: Any) -> None:
    if isinstance(connection.driver_connection, sqlite3.Connection):
        with closing(sqlite3.connect(copy)) as source:
            source.backup(connection.driver_connection)
        return
    # The file is encrypted, so its pages differ. https://www.zetetic.net/sqlcipher/sqlcipher-api/#sqlcipher_export
    cursor = connection.cursor()
    cursor.execute("ATTACH DATABASE ? AS copy KEY ''", (str(copy),))
    cursor.execute("BEGIN")  # one transaction, and not one for each table
    cursor.execute("SELECT sqlcipher_export('main', 'copy')")
    cursor.execute("COMMIT")
    cursor.execute("DETACH DATABASE copy")


@pytest.fixture
def settings(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Settings]:
    """Settings for a test: a folder of its own, and stand-ins for modules that are not enabled.

    With `NX_TEST_DATABASE=postgres`, every test runs on PostgreSQL instead of SQLite.
    """
    made = Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=_module_under_test(request),
        disable_modules=PLAYED - _module_under_test(request),
    )
    if os.environ.get("NX_TEST_DATABASE") != "postgres":
        yield made
        return
    # The tests of `security` give the database to another user, and that works only while it is empty.
    is_empty = "security" in made.enable_modules
    template = "template1" if is_empty else request.getfixturevalue("_postgres_templates")(made)
    with new_postgres(template) as address:
        yield replace(made, database_url=address)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """An HTTP client that is signed in to an engine with an empty workspace."""
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(
        create_app(settings), BASE_URL, headers=headers, raise_server_exceptions=False
    ) as opened:
        yield opened


@pytest.fixture
def workspace(client: TestClient) -> db.Database:
    """An empty workspace. Services can use `db.session()` and `registry.get()` at once."""
    return db.current()


@pytest.fixture
def fakes() -> Iterator[registry.Registry]:
    """A registry in which every module is played by its stand-in. Needs no workspace."""
    before = registry.current()
    active = registry.Registry((), allow_fakes=True)
    registry.use(active)
    yield active
    registry.use(before)


def write_certificate(
    folder: Path,
    addresses: Sequence[str] = ("127.0.0.1",),
    *,
    names: Sequence[str] = ("tls.crt", "tls.key"),
    password: str | None = None,
) -> tuple[Path, Path]:
    """Write one that signs itself, and its key, for these addresses. Whoever trusts the first file trusts it."""
    folder.mkdir(exist_ok=True)
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Made-up company")])
    alternatives = x509.SubjectAlternativeName([x509.IPAddress(ip_address(it)) for it in addresses])
    # macOS asks for the use: https://support.apple.com/en-us/103769
    use = x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH])
    certificate = (
        x509.CertificateBuilder(name, name, key.public_key(), x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(alternatives, critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(use, critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    locked: serialization.KeySerializationEncryption = serialization.NoEncryption()
    if password:
        locked = serialization.BestAvailableEncryption(password.encode())
    public, private = (folder / it for it in names)
    public.write_bytes(certificate.public_bytes(pem))
    private.write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, locked))
    return public, private

"""The contract, run against the fake."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler

import httpx
import pytest

from nx_engine.contracts.security import (
    LOCAL_USER,
    Actor,
    ActorKind,
    EgressPurpose,
    EgressRefusal,
    EgressRefusedError,
    EgressState,
    Right,
    SecretStoreState,
    Security,
)
from nx_engine.fakes.security import (
    FakeAudit,
    FakeEgress,
    FakeFileScanner,
    FakeRetention,
    FakeSecrets,
    FakeSecurity,
    FakeWorkspaceFiles,
)
from nx_engine.modules.security.tests.contract_suite import (
    AuditSuite,
    EgressSuite,
    FileScannerSuite,
    RetentionSuite,
    SecretsSuite,
    WorkspaceFilesSuite,
)
from nx_engine.modules.security.tests.internet import LocalServer


def test_the_fake_is_a_whole_security_module() -> None:
    security = FakeSecurity()
    assert isinstance(security, Security)
    assert security.is_fake


def test_the_fake_knows_people() -> None:
    identity = FakeSecurity().identity
    ana = identity.add("Ana", Right.LOOK, Right.APPROVE, email="ana@example.com")
    ben = identity.add("Ben", Right.LOOK)
    assert identity.people_with(Right.LOOK) == [ana, ben] and identity.people_with(
        Right.APPROVE
    ) == [ana]
    assert identity.person(ben.id) == ben and identity.person("nobody") is None
    assert identity.person_can(ana.id, Right.APPROVE, "p-1")
    assert not identity.person_can(ben.id, Right.APPROVE, "p-1")
    script = Actor(kind=ActorKind.AGENT, name="Night upload", id="key-1")
    with identity.acting_as(script):
        assert identity.current() == script
    assert identity.current() == LOCAL_USER


class TestFakeAudit(AuditSuite):
    @pytest.fixture
    def audit(self) -> FakeAudit:
        return FakeAudit()

    @pytest.fixture
    def break_log(self, audit: FakeAudit) -> Callable[[], None]:
        return lambda: setattr(audit, "available", False)


class TestFakeSecrets(SecretsSuite):
    @pytest.fixture
    def secrets(self) -> FakeSecrets:
        return FakeSecrets()

    @pytest.fixture
    def lock(self, secrets: FakeSecrets) -> Callable[[], None]:
        return lambda: setattr(secrets, "state", SecretStoreState.LOCKED)

    @pytest.fixture
    def remove_store(self, secrets: FakeSecrets) -> Callable[[], None]:
        return lambda: setattr(secrets, "state", SecretStoreState.UNAVAILABLE)

    @pytest.fixture
    def lose(self, secrets: FakeSecrets) -> Callable[[str], None]:
        return secrets.lose


class TestFakeEgress(EgressSuite):
    @pytest.fixture
    def egress(self) -> FakeEgress:
        return FakeEgress()

    @pytest.fixture
    def answer(
        self, egress: FakeEgress
    ) -> Callable[[Callable[[httpx.Request], httpx.Response]], None]:
        return lambda respond: setattr(egress, "respond", respond)

    @pytest.fixture
    def lead(self, egress: FakeEgress) -> Callable[[str, list[str]], None]:
        return egress.names.__setitem__

    def test_the_fake_never_connects_to_another_computer(self, egress: FakeEgress) -> None:
        egress.allow("models.example.com", 443, self.PURPOSE)
        with egress.client(self.PURPOSE) as http, pytest.raises(EgressRefusedError) as error:
            http.get("https://models.example.com/")
        assert error.value.refusal is EgressRefusal.CHECK_FAILED

    def test_offline(self, egress: FakeEgress) -> None:
        egress.allow("models.example.com", 443, self.PURPOSE)
        egress.offline = True
        assert self.refusal(egress, "https://models.example.com/") is EgressRefusal.OFFLINE_MODE

    @pytest.fixture
    def local_server(self) -> Iterator[str]:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["content-length"]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body.upper())

            def log_message(self, *_: object) -> None:
                pass

        server = LocalServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}/"
        server.shutdown()
        server.server_close()

    def test_a_process_on_this_computer_is_really_called(
        self, egress: FakeEgress, local_server: str
    ) -> None:
        with egress.client(EgressPurpose.LOCAL_PROCESS) as http:
            assert http.post(local_server, content=b"hello").content == b"HELLO"

        async def call() -> bytes:
            async with egress.async_client(EgressPurpose.LOCAL_PROCESS) as http:
                return (await http.post(local_server, content=b"hello")).content

        assert asyncio.run(call()) == b"HELLO"
        assert [c.state for c in egress.connections] == [EgressState.DONE, EgressState.DONE]
        assert [c.bytes_sent for c in egress.connections] == [5, 5]


class TestFakeWorkspaceFiles(WorkspaceFilesSuite):
    @pytest.fixture
    def files(self) -> FakeWorkspaceFiles:
        return FakeWorkspaceFiles()


class TestFakeFileScanner(FileScannerSuite):
    @pytest.fixture
    def scanner(self) -> FakeFileScanner:
        return FakeFileScanner()


class TestFakeRetention(RetentionSuite):
    @pytest.fixture
    def retention(self) -> FakeRetention:
        return FakeRetention()

    @pytest.fixture
    def hold(self, retention: FakeRetention) -> Callable[[str, str], None]:
        return retention.holds.__setitem__

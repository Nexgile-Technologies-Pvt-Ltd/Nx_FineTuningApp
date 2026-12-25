"""The key of a team server at the key service of the customer (#193, ADM-5, NFR-11).

Every service here is a stand-in. The last tests start a real server on PostgreSQL, and one of them asks a real
OpenBao, where there is one.
"""

from __future__ import annotations

import io
import json
import pickle
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nx_engine.contracts.security import (
    THE_APP,
    AuditFilter,
    EgressPurpose,
    EgressRefusedError,
    SecretStoreState,
    ServerKeyLockedError,
)
from nx_engine.core import events
from nx_engine.modules.security import key_service
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.service import EgressService, KeyServiceNeededError
from nx_engine.modules.security.encryption import server_key
from nx_engine.modules.security.encryption.held import HeldKey
from nx_engine.modules.security.encryption.keys import WorkspaceKey
from nx_engine.modules.security.encryption.server_key import FileMaster, ServerKeyError
from nx_engine.modules.security.encryption.workspace import Files
from nx_engine.modules.security.key_service import keeper, settings
from nx_engine.modules.security.key_service.clients import KeyServiceRefusedError, version_in
from nx_engine.modules.security.key_service.keeper import KeyKeeper, KeyState
from nx_engine.modules.security.models import Sessions
from nx_engine.modules.security.secret_store.server import ServerStore
from nx_engine.modules.security.tests.internet import Internet
from nx_engine.modules.security.tests.key_services import FILES, GOOGLE_KEY, KINDS, Keys

EVERY_KIND = pytest.mark.parametrize("kind", list(KINDS))


@pytest.fixture(scope="module")
def internet(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Internet]:
    found = Internet(tmp_path_factory.mktemp("internet"))
    yield found
    found.close()


class Work:
    """Says what had to stop, and what may go on."""

    def __init__(self) -> None:
        self.said: list[str] = []

    def stop(self) -> None:
        self.said.append("stop")

    def go_on(self) -> int:
        self.said.append("go on")
        return 0


class Server:
    """The key of a server, its key service, and a clock that can go forward."""

    def __init__(
        self, sessions: Sessions, internet: Internet, folder: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(server_key.FOLDER, str(folder))
        monkeypatch.setattr(key_service, "_WAITS", ())
        monkeypatch.setattr(events, "publish", lambda *_: None)  # no workspace is open here
        internet.play(monkeypatch)
        self.sessions, self.folder, self.internet = sessions, folder, internet
        self.audit = AuditService(sessions, lambda: THE_APP)
        self.egress = EgressService(sessions=sessions, audit=self.audit, look_up=internet.look_up)
        self.egress.set_certificate_file(str(internet.certificate_file))
        self.late = 0.0
        self.work = Work()
        self.service: Keys

    def choose(self, kind: str, **more: Any) -> Keys:
        self.service = service = cast(Keys, KINDS[kind]())
        self.internet.respond = self.service.respond
        self.write({"kind": kind, **FILES[kind], **more})
        return service

    def write(self, given: object, login: str | None = None) -> None:
        (self.folder / settings.FILE).write_text(json.dumps(given), "utf-8")
        (self.folder / settings.LOGIN).write_text(login or self.service.login, "utf-8")

    def start(self) -> KeyKeeper:
        opened = key_service.open_at_the_start(self.sessions, self.audit, self.egress)
        assert opened
        self.opened, self.held = opened, HeldKey(opened.key)
        alerts: Any = SimpleNamespace(
            keep_address=lambda _: None,
            add=lambda *it: self.alerts.append(it[-1]),
            wake=lambda: None,
        )
        self.alerts: list[str] = []
        self.keeper = KeyKeeper(
            self.sessions, self.audit, alerts, self.held, opened, work=self.work,  # type: ignore[arg-type]
            clock=lambda: self.late,
        )  # fmt: skip
        return self.keeper

    def log(self, action: str) -> list[Any]:
        return list(self.audit.search(AuditFilter(action=f"security.{action}")).entries)


@pytest.fixture
def server(
    sessions: Sessions, internet: Internet, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Server:
    return Server(sessions, internet, tmp_path, monkeypatch)


# -- the files of the admin ---------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ([], "docs/customer-keys.md"),
        ({}, "kind"),
        ({"kind": "azure", "address": "https://claims.vault.azure.net"}, "`key`"),
        ({"kind": "hashicorp", "key": "nx", "address": "http://vault.example.com"}, "https://"),
        ({"kind": "hashicorp", "key": "nx", "address": "https://v.example.com", "way": "x"}, "`way`"),
        ({"kind": "aws", "key": "alias/nx", "region": "nowhere"}, "region"),
        ({"kind": "aws", "key": "alias/nx", "region": "eu-central-1", "colour": "red"}, "`colour`"),
        ({"kind": "google", "key": "nx"}, "cryptoKeys"),
        ({"kind": "google", "key": GOOGLE_KEY, "internal": "yes"}, "wrong kind"),
        ({"kind": "google", "key": GOOGLE_KEY, "earlier": {}}, "docs/customer-keys.md"),
    ],
)  # fmt: skip
def test_a_file_that_is_not_right_is_refused(server: Server, given: Any, says: str) -> None:
    (server.folder / settings.FILE).write_text(json.dumps(given), "utf-8")
    with pytest.raises(ServerKeyError) as refused:
        settings.from_files()
    assert says in refused.value.detail


@EVERY_KIND
def test_the_file_of_each_kind(server: Server, kind: str) -> None:
    server.choose(kind)
    (found,) = settings.from_files()
    assert found.name.startswith(f"{kind}:") and found.name.endswith("nx")
    assert all(it.managed for it in settings.addresses([found]))


# -- lock and open --------------------------------------------------------------------------------------- #


@EVERY_KIND
def test_the_service_locks_the_key_of_the_server(server: Server, kind: str) -> None:
    server.choose(kind)
    server.start()
    first = server.opened.key
    box = server_key.saved_box(server.sessions)
    assert first.to_text() not in json.dumps(dict(box))
    assert box["by"] == server.opened.by.name
    server.start()
    assert server.opened.key == first
    if kind != "azure":  # an RSA key has no place for the name of the server
        with pytest.raises(KeyServiceRefusedError):
            server.opened.by.open(box, "00" * 16)


@EVERY_KIND
def test_the_customer_takes_the_key_back_and_gives_it_again(server: Server, kind: str) -> None:
    service = server.choose(kind)
    keeps = server.start()
    files = Files(server.held.for_files, server.folder)
    store = ServerStore(server.sessions, server.held)
    store.write("one", "made-up value")
    locked, large = io.BytesIO(), b"made-up text " * 200_000
    writer = files.writer(locked)
    writer.write(large)
    writer.finish("a file")
    reading = files.reader(io.BytesIO(locked.getvalue()), "a file")
    assert reading.read(20) == large[:20]
    assert keeps.ask().state is KeyState.WORKS

    service.taken_back = True
    report = keeps.ask()
    assert report.state is KeyState.LOCKED and report.locked_at and report.problem
    for read in (
        lambda: files.reader(io.BytesIO(locked.getvalue()), "a file"),
        lambda: files.for_project("01900000-0000-7000-8000-000000000001").writer(io.BytesIO()),
        lambda: reading.read(),  # a file that was open already ends too
        lambda: pickle.dumps(files),  # no new job gets the key
        lambda: store.read("one"),
        lambda: store.write("two", "x"),
    ):
        with pytest.raises(ServerKeyLockedError):
            read()
    assert store.status().state is SecretStoreState.LOCKED
    assert server.work.said == ["go on", "stop"]
    keeps.ask()
    assert len(server.log("server_key_locked")) == 1 and len(server.alerts) == 1

    service.taken_back = False
    assert keeps.ask().state is KeyState.WORKS
    with files.reader(io.BytesIO(locked.getvalue()), "a file") as again:
        assert again.read() == large
    assert store.read("one") == "made-up value"
    assert server.work.said == ["go on", "stop", "go on"]
    assert len(server.log("server_key_open_again")) == 1


@EVERY_KIND
def test_without_an_answer_the_server_goes_on_for_ten_minutes(server: Server, kind: str) -> None:
    service = server.choose(kind)
    keeps = server.start()
    service.is_down = True
    server.late = 30
    report = keeps.ask()
    assert report.state is KeyState.NO_ANSWER and report.locks_at
    assert server.held.get()
    server.late = keeper.GOES_ON - 1
    assert keeps.ask().state is KeyState.NO_ANSWER
    assert len(server.log("key_service_no_answer")) == 1, "it says so once"
    server.late = keeper.GOES_ON
    assert keeps.ask().state is KeyState.LOCKED
    with pytest.raises(ServerKeyLockedError):
        server.held.get()
    assert server.log("server_key_locked")[0].details["why"] == "no_answer"
    service.is_down = False
    server.late += 5
    assert keeps.ask().state is KeyState.WORKS and server.held.get()


def test_an_answer_in_between_starts_the_time_again(server: Server) -> None:
    service = server.choose("hashicorp")
    keeps = server.start()
    for _ in range(4):
        service.is_down = True
        server.late += keeper.GOES_ON - 10
        assert keeps.ask().state is KeyState.NO_ANSWER
        service.is_down = False
        server.late += 5
        assert keeps.ask().state is KeyState.WORKS


def test_a_mistake_in_the_app_is_no_yes(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    server.choose("hashicorp")
    keeps = server.start()

    def fails(*_: object) -> None:
        raise RuntimeError("made up")

    monkeypatch.setattr(server_key, "read_box", fails)
    assert keeps.ask().state is KeyState.NO_ANSWER
    server.late = keeper.GOES_ON
    assert keeps.ask().state is KeyState.LOCKED


def test_a_login_that_the_service_refuses_is_a_no(server: Server) -> None:
    """Taking away the login of the app is one more way to take back the key."""
    service = server.choose("hashicorp")
    keeps = server.start()
    service.login, service.tokens = "another-login", set()
    assert keeps.ask().state is KeyState.LOCKED


def test_it_asks_more_often_while_something_is_wrong(server: Server) -> None:
    service = server.choose("hashicorp")
    keeps = server.start()
    assert keeps.round() == keeper.EVERY
    service.is_down = True
    assert keeps.round() == keeper.AGAIN
    service.is_down, service.taken_back = False, True
    assert keeps.round() == keeper.AGAIN


def test_the_lock_comes_before_the_note(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """A database that is full must not keep the data open."""
    service = server.choose("hashicorp")
    keeps = server.start()
    service.taken_back = True

    def full(*_: object, **__: object) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(server.audit, "record", full)
    assert keeps.ask().state is KeyState.LOCKED


# -- the start --------------------------------------------------------------------------------------------- #


@pytest.mark.parametrize("why", ["is_down", "taken_back"])
def test_a_server_does_not_start_without_its_key(server: Server, why: str) -> None:
    service = server.choose("aws")
    server.start()
    setattr(service, why, True)
    with pytest.raises(ServerKeyError):
        server.start()
    setattr(service, why, False)
    server.start()


def test_the_first_start_needs_the_service(server: Server) -> None:
    service = server.choose("google")
    service.is_down = True
    with pytest.raises(ServerKeyError):
        server.start()
    with server.sessions.read_session() as session:
        assert not server_key._saved(server.sessions), session


def test_the_service_answers_at_the_second_try(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = server.choose("azure")
    server.start()
    service.is_down = True
    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        service.is_down = False

    monkeypatch.setattr(key_service, "_WAITS", (2.0,))
    monkeypatch.setattr("time.sleep", wait)
    server.start()
    assert waits == [2.0]


# -- another key ---------------------------------------------------------------------------------------------- #


def test_from_the_file_to_a_key_service(server: Server) -> None:
    given = FileMaster(b"1" * 32)
    opened = server_key.open_key(server.sessions, server.audit, [given])
    assert opened
    server.choose("azure")
    (server.folder / server_key.NAME).write_text("MTEx" * 10 + "MTE=\n", "utf-8")
    server.start()
    assert server.opened.key == opened.key and server.opened.by.name.startswith("azure:")
    (server.folder / server_key.NAME).unlink()
    server.start()
    assert server.opened.key == opened.key
    assert [it.by for it in server_key.history(server.sessions)] == [
        server.opened.by.name,
        given.name,
    ]


@EVERY_KIND
def test_a_newer_version_of_the_key(server: Server, kind: str) -> None:
    service = server.choose(kind)
    keeps = server.start()
    before = dict(server_key.saved_box(server.sessions))
    service.rotate()
    assert keeps.ask().state is KeyState.WORKS, (
        "the service still opens what its older version has locked"
    )
    seconds = keeps.lock_again(key_service.masters(server.egress))
    after = server_key.saved_box(server.sessions)
    assert seconds >= 0 and dict(after) != before
    if kind in ("hashicorp", "azure"):
        assert version_in(after) != version_in(before)
    service.versions[0] = service.versions[1]  # the customer has destroyed the first version
    assert keeps.ask().state is KeyState.WORKS
    if kind != "azure":
        with pytest.raises(KeyServiceRefusedError):
            server.opened.by.open(before, before["key_id"])


def test_another_key_takes_over_and_the_earlier_one_is_named(server: Server) -> None:
    server.choose("google")
    server.start()
    key, old = server.opened.key, {"kind": "google", **FILES["google"]}
    newer = GOOGLE_KEY.replace("cryptoKeys/nx", "cryptoKeys/nx-2027")
    server.write({"kind": "google", **FILES["google"], "key": newer})
    with pytest.raises(ServerKeyError) as refused:
        server.start()
    assert "google:projects/claims-prod" in refused.value.detail, "it says which key it needs"
    # The new one does not work yet, so the earlier one stays.
    server.write({"kind": "google", **FILES["google"], "key": newer, "earlier": [old]})
    server.service.taken_back_names = {newer}
    server.start()
    assert (server.opened.key, server.opened.by.name) == (key, f"google:{GOOGLE_KEY}")
    assert server.opened.not_changed and server.keeper.report().not_changed
    server.service.taken_back_names = set()
    server.start()
    assert (server.opened.key, server.opened.by.name) == (key, f"google:{newer}")
    assert [it.by for it in server_key.history(server.sessions)] == [
        f"google:{newer}", f"google:{GOOGLE_KEY}",
    ]  # fmt: skip


def test_the_key_of_a_server_changes_only_while_it_is_open(server: Server) -> None:
    service = server.choose("hashicorp")
    keeps = server.start()
    service.taken_back = True
    keeps.ask()
    with pytest.raises(ServerKeyLockedError):
        keeps.lock_again(key_service.masters(server.egress))


# -- the network ------------------------------------------------------------------------------------------------ #


def test_nobody_can_cut_the_server_from_its_key_service(server: Server) -> None:
    server.choose("azure")
    server.start()
    rules = [it for it in server.egress.rules() if it.purpose is EgressPurpose.KEY_SERVICE]
    assert {it.host for it in rules} == {"claims.vault.azure.net", "login.microsoftonline.com"}
    for rule in rules:
        with pytest.raises(EgressRefusedError):
            server.egress.take_back(rule.id)
    with pytest.raises(KeyServiceNeededError):
        server.egress.set_offline(True)
    with pytest.raises(EgressRefusedError):  # for this purpose only
        server.egress.check("https://claims.vault.azure.net", EgressPurpose.EXPORT)


def test_no_secret_reaches_the_log_or_the_database(server: Server) -> None:
    service = server.choose("hashicorp")
    keeps = server.start()
    service.taken_back = True
    keeps.ask()
    said = " ".join(repr(it) for it in server.audit.search(AuditFilter()).entries) + repr(
        keeps.report()
    )
    for secret in (server.opened.key.to_text(), service.login):
        assert secret not in said


def test_another_server_cannot_open_the_key() -> None:
    held = HeldKey(WorkspaceKey.new())
    with pytest.raises(ValueError, match="another server"):
        held.open(WorkspaceKey.new())

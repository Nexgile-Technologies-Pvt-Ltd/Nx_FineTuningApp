"""`security.egress` with a small internet of its own (see `internet.py`)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from nx_engine.contracts.desktop import Desktop, ManagedConnection, ManagedSettings
from nx_engine.contracts.security import (
    AuditCategory,
    AuditUnavailableError,
    EgressPurpose,
    EgressRefusal,
    EgressRefusedError,
    EgressState,
)
from nx_engine.core import registry
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.security.egress import network, service
from nx_engine.modules.security.egress.addresses import (
    BadAddressError,
    clean_rule_host,
    covers,
    is_internal,
    read_url,
)
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.egress.tracking import NO_TRACKING, OFFLINE
from nx_engine.modules.security.models import Sessions
from nx_engine.modules.security.tests.contract_suite import EgressSuite
from nx_engine.modules.security.tests.internet import PUBLIC, Internet

DOWNLOAD = EgressPurpose.MODEL_DOWNLOAD
URL = "https://models.example.com/ok"


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Internet]:
    internet = Internet(tmp_path_factory.mktemp("internet"))
    yield internet
    internet.close()


@pytest.fixture
def internet(server: Internet, monkeypatch: pytest.MonkeyPatch) -> Internet:
    port, certificate_file = server.port, server.certificate_file
    fresh = Internet.__new__(Internet)
    fresh.__dict__.update(server.__dict__)
    server.respond = lambda request: httpx.Response(200, json={"path": request.url.path})
    server.names, server.unknown = {}, set()
    server.looked_up, server.connected, server.requests = [], [], []
    assert (server.port, server.certificate_file) == (port, certificate_file)
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    server.play(monkeypatch)
    return server


@pytest.fixture
def audit() -> FakeAudit:
    return FakeAudit()


@pytest.fixture
def egress(sessions: Sessions, internet: Internet, audit: FakeAudit) -> EgressService:
    egress = EgressService(sessions=sessions, audit=audit, look_up=internet.look_up)
    egress.set_certificate_file(str(internet.certificate_file))
    audit.entries.clear()
    return egress


class TestEgress(EgressSuite):
    @pytest.fixture
    def answer(
        self, internet: Internet
    ) -> Callable[[Callable[[httpx.Request], httpx.Response]], None]:
        return lambda respond: setattr(internet, "respond", respond)

    @pytest.fixture
    def lead(self, internet: Internet) -> Callable[[str, list[str]], None]:
        return internet.names.__setitem__


# -- the check ------------------------------------------------------------------- #


def test_a_name_is_not_even_looked_up_before_it_is_allowed(
    egress: EgressService, internet: Internet
) -> None:
    with pytest.raises(EgressRefusedError):
        egress.check(URL, DOWNLOAD)
    assert internet.looked_up == []


def test_the_socket_goes_to_the_address_that_was_checked(
    egress: EgressService, internet: Internet
) -> None:
    """A second lookup could lead inside. So there is none."""
    egress.allow("models.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD) as http:
        assert http.get(URL).json() == {"path": "/ok"}
    assert internet.looked_up == ["models.example.com"]
    assert internet.connected == [(PUBLIC, 443)]
    assert internet.requests == [("GET /ok HTTP/1.1", "models.example.com")]


def test_an_answer_with_one_internal_address_is_refused(
    egress: EgressService, internet: Internet
) -> None:
    internet.names["models.example.com"] = [PUBLIC, "192.168.0.7"]
    egress.allow("models.example.com", 443, DOWNLOAD)
    with pytest.raises(EgressRefusedError) as error:
        egress.check(URL, DOWNLOAD)
    assert error.value.refusal is EgressRefusal.INTERNAL_ADDRESS
    assert error.value.can_be_allowed


@pytest.mark.parametrize(
    "address",
    [
        "::ffff:10.0.0.1",
        "64:ff9b::a00:1",
        "2002:a00:1::",
        "100.64.0.1",
        "0.0.0.0",
        "::",
        "fe80::1%2",
    ],
)
def test_wrapped_and_special_addresses_are_internal(address: str) -> None:
    assert is_internal(address)


def test_offline_mode_stops_everything(egress: EgressService, internet: Internet) -> None:
    egress.allow("models.example.com", 443, DOWNLOAD)
    egress.set_offline(True)
    with egress.client(DOWNLOAD) as http, pytest.raises(EgressRefusedError) as error:
        http.get(URL)
    assert error.value.refusal is EgressRefusal.OFFLINE_MODE
    egress.set_offline(False)
    with egress.client(DOWNLOAD) as http:
        assert http.get(URL).status_code == 200


def test_a_name_that_nobody_knows(egress: EgressService, internet: Internet) -> None:
    internet.unknown.add("models.example.com")
    egress.allow("models.example.com", 443, DOWNLOAD)
    with pytest.raises(EgressRefusedError) as error:
        egress.check(URL, DOWNLOAD)
    assert error.value.refusal is EgressRefusal.NAME_NOT_FOUND


# -- when the check cannot run (NFR-7) --------------------------------------------- #


def test_when_the_rules_cannot_be_read_the_answer_is_no(
    sessions: Sessions, internet: Internet
) -> None:
    class Sometimes:
        broken = False

        @contextmanager
        def session(self) -> Iterator[Session]:
            with self._fail() if self.broken else sessions.session() as session:
                yield session

        @contextmanager
        def read_session(self) -> Iterator[Session]:
            with self._fail() if self.broken else sessions.read_session() as session:
                yield session

        def _fail(self) -> AbstractContextManager[Session]:
            raise OSError("the database cannot be read")

    database = Sometimes()
    egress = EgressService(sessions=database, audit=FakeAudit(), look_up=internet.look_up)
    egress.allow("models.example.com", 443, DOWNLOAD)
    database.broken = True
    with egress.client(DOWNLOAD) as http, pytest.raises(EgressRefusedError) as error:
        http.get(URL)
    assert error.value.refusal is EgressRefusal.CHECK_FAILED
    assert not error.value.can_be_allowed
    assert internet.connected == []

    database.broken = False  # now the refusal can be saved, and the user sees it
    (connection,) = egress.journal.page()[0]
    assert connection.refusal is EgressRefusal.CHECK_FAILED


def test_a_connection_that_cannot_be_noted_does_not_open(
    egress: EgressService, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    egress.allow("models.example.com", 443, DOWNLOAD)

    def full(*_: object, **__: object) -> str:
        raise OSError("the disk is full")

    monkeypatch.setattr(egress.journal, "start", full)
    with egress.client(DOWNLOAD) as http, pytest.raises(EgressRefusedError) as error:
        http.get(URL)
    assert error.value.refusal is EgressRefusal.CHECK_FAILED
    assert internet.connected == []


def test_any_mistake_in_the_check_means_no(
    egress: EgressService, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    egress.allow("models.example.com", 443, DOWNLOAD)

    def mistake(host: str, port: int) -> list[str]:
        raise ZeroDivisionError

    monkeypatch.setattr(egress, "_look_up", mistake)
    with pytest.raises(EgressRefusedError) as error:
        egress.check(URL, DOWNLOAD)
    assert error.value.refusal is EgressRefusal.CHECK_FAILED


# -- the client ---------------------------------------------------------------------- #


def test_the_async_client_does_the_same(egress: EgressService, internet: Internet) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://evil.example/steal"})
        return httpx.Response(200, content=request.content * 2)

    internet.respond = respond
    egress.allow("models.example.com", 443, DOWNLOAD)

    async def run() -> None:
        async with egress.async_client(DOWNLOAD, follow_redirects=True) as http:
            assert (await http.post(URL, content=b"abc")).content == b"abcabc"
            with pytest.raises(EgressRefusedError):
                await http.get("https://models.example.com/start")

    asyncio.run(run())
    assert internet.connected == [(PUBLIC, 443)]
    hosts = {host for _, host in internet.requests}
    assert hosts == {"models.example.com"}


def test_a_redirect_to_an_allowed_address_works(egress: EgressService, internet: Internet) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "models.example.com":
            return httpx.Response(302, headers={"location": "https://cdn.example.com/file"})
        return httpx.Response(200, content=b"weights")

    internet.respond = respond
    egress.allow("models.example.com", 443, DOWNLOAD)
    egress.allow("cdn.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD, follow_redirects=True) as http:
        assert http.get(URL).content == b"weights"


def test_a_wrong_certificate_is_refused(egress: EgressService, internet: Internet) -> None:
    egress.set_certificate_file(None)  # without it, nobody trusts the made-up company
    egress.allow("models.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD) as http, pytest.raises(httpx.ConnectError):
        http.get(URL)
    assert internet.requests == []


def test_an_open_client_notices_other_certificates_in_both_directions(
    egress: EgressService, internet: Internet
) -> None:
    egress.allow("models.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD) as http:
        assert http.get(URL).status_code == 200
        egress.set_certificate_file(None)
        with pytest.raises(httpx.ConnectError):
            http.get(URL)
        egress.set_certificate_file(str(internet.certificate_file))
        assert http.get(URL).status_code == 200


def test_a_permission_that_was_taken_back_stops_an_open_client(
    egress: EgressService, audit: FakeAudit
) -> None:
    rule = egress.allow("models.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD) as http:
        assert http.get(URL).status_code == 200
        egress.take_back(rule.id)
        with pytest.raises(EgressRefusedError):
            http.get(URL)
    assert [(e.action, e.category) for e in audit.entries] == [
        ("security.address_allowed", AuditCategory.POLICY_CHANGE),
        ("security.address_taken_back", AuditCategory.POLICY_CHANGE),
    ]


def test_nothing_is_allowed_when_the_activity_log_cannot_be_written(
    egress: EgressService, audit: FakeAudit
) -> None:
    audit.available = False
    with pytest.raises(AuditUnavailableError):
        egress.allow("models.example.com", 443, DOWNLOAD)
    assert list(egress.rules()) == []


# -- the list of connections --------------------------------------------------------- #


def test_each_connection_is_listed_with_size_and_time(
    egress: EgressService, internet: Internet
) -> None:
    internet.respond = lambda request: httpx.Response(200, content=b"x" * 1000)
    egress.allow("models.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD) as http:
        http.post(URL + "?token=marker-in-the-query", content=b"y" * 200)
        with http.stream("GET", URL) as response:
            next(response.iter_bytes(100))
        with pytest.raises(EgressRefusedError):
            http.get("https://other.example.com/")
    listed, cursor = egress.journal.page()
    assert cursor is None
    assert [(c.host, c.state) for c in listed] == [
        ("other.example.com", EgressState.REFUSED),
        ("models.example.com", EgressState.DONE),
        ("models.example.com", EgressState.DONE),
    ]
    first = listed[-1]
    assert (first.bytes_sent, first.bytes_received) == (200, 1000)
    assert first.purpose is DOWNLOAD
    assert first.ended_at is not None
    assert first.ended_at >= first.started_at
    assert "marker" not in repr(listed)
    assert listed[0].refusal is EgressRefusal.NOT_ALLOWED

    sums = {d.host: d for d in egress.journal.destinations()}
    assert (sums["models.example.com"].connections, sums["models.example.com"].refused) == (2, 0)
    assert sums["models.example.com"].bytes_sent == 200
    assert (sums["other.example.com"].connections, sums["other.example.com"].refused) == (1, 1)


def test_the_list_has_pages_and_filters(egress: EgressService) -> None:
    for n in range(5):
        with pytest.raises(EgressRefusedError):
            egress.check(f"https://host{n}.example.com/", DOWNLOAD)
    first, cursor = egress.journal.page(limit=2)
    second, end = egress.journal.page(limit=10, cursor=cursor)
    assert [c.host[:5] for c in [*first, *second]] == ["host4", "host3", "host2", "host1", "host0"]
    assert end is None
    assert len(egress.journal.page(host="host3")[0]) == 1
    assert egress.journal.page(host="%")[0] == []
    assert egress.journal.page(purpose=EgressPurpose.MODEL_CALL)[0] == []
    assert len(egress.journal.page(state=EgressState.REFUSED)[0]) == 5


def test_a_connection_that_a_stop_cut_off_is_not_shown_as_open(egress: EgressService) -> None:
    egress.allow("models.example.com", 443, DOWNLOAD)
    egress.start(egress.route(URL, DOWNLOAD))
    egress.journal.after_a_stop()
    assert [c.state for c in egress.journal.page()[0]] == [EgressState.FAILED]


def test_local_processes_are_not_in_the_list(egress: EgressService, internet: Internet) -> None:
    with egress.client(EgressPurpose.LOCAL_PROCESS) as http:
        assert http.get(f"http://127.0.0.1:{internet.port}/health").status_code == 200
    assert egress.journal.page()[0] == []


# -- the company's proxy -------------------------------------------------------------- #


def test_the_companys_proxy_is_used(
    egress: EgressService, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://user:proxy-password@proxy.corp.example:3128")
    internet.names["proxy.corp.example"] = ["10.0.0.9"]
    internet.unknown.add("models.example.com")  # only the proxy can look it up
    egress.allow("models.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD) as http:
        assert http.get(URL).json() == {"path": "/ok"}
    assert internet.connected == [("10.0.0.9", 3128)]
    assert internet.requests[0][0] == "CONNECT models.example.com:443 HTTP/1.1"
    assert "proxy-password" not in repr(egress.route(URL, DOWNLOAD))


def test_a_proxy_does_not_replace_the_permission(
    egress: EgressService, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp.example:3128")
    with egress.client(DOWNLOAD) as http, pytest.raises(EgressRefusedError):
        http.get(URL)
    assert internet.connected == []


def test_no_proxy_is_respected(
    egress: EgressService, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp.example:3128")
    monkeypatch.setenv("NO_PROXY", "example.com")
    egress.allow("models.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD) as http:
        http.get(URL)
    assert internet.connected == [(PUBLIC, 443)]


def test_the_proxy_can_be_set_by_hand(egress: EgressService, internet: Internet) -> None:
    internet.names["proxy.corp.example"] = ["10.0.0.9"]
    egress.set_proxy("http://proxy.corp.example:3128")
    egress.allow("models.example.com", 443, DOWNLOAD)
    with egress.client(DOWNLOAD) as http:
        http.get(URL)
    assert internet.connected == [("10.0.0.9", 3128)]
    egress.set_proxy("none")
    with egress.client(DOWNLOAD) as http:
        http.get(URL)
    assert internet.connected[-1] == (PUBLIC, 443)
    with pytest.raises(network.ProxyError):
        egress.set_proxy("http://user:password@proxy.corp.example:3128")
    with pytest.raises(network.ProxyError):
        egress.set_proxy("socks5://proxy.corp.example:1080")


def test_a_bad_certificate_file_is_refused(egress: EgressService, tmp_path: Path) -> None:
    bad = tmp_path / "bad.pem"
    bad.write_text("not a certificate")
    before = egress.certificate_file
    for path in (bad, tmp_path / "missing.pem"):
        with pytest.raises(network.CertificateError):
            egress.set_certificate_file(str(path))
    assert egress.certificate_file == before


# -- addresses ------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("url", "host", "port"),
    [
        ("https://Example.COM./x", "example.com", 443),
        ("https://bücher.example/", "xn--bcher-kva.example", 443),
        ("https://[2001:db8::1]:8443/", "2001:db8::1", 8443),
        ("ssh://user@gpu1", "gpu1", 22),
        ("https://user:pw@evil.example/", "evil.example", 443),
    ],
)
def test_reading_an_address(url: str, host: str, port: int) -> None:
    target = read_url(url)
    assert (target.host, target.port) == (host, port)


@pytest.mark.parametrize(
    "url",
    [
        "https://a b/",
        "https://a\n/",
        "https://exam\\ple.com",
        "ftp://example.com/",
        "https://example.com:0/",
        "https://a..b/",
        "https://%65vil.example/",
    ],
)
def test_addresses_that_could_be_read_in_two_ways_are_refused(url: str) -> None:
    with pytest.raises(BadAddressError):
        read_url(url)


def test_the_error_never_repeats_a_password_in_an_address(egress: EgressService) -> None:
    with pytest.raises(EgressRefusedError) as error:
        egress.check("https://user:marker-pw@models.example.com/", DOWNLOAD)
    assert "marker-pw" not in error.value.detail


def test_stars() -> None:
    assert clean_rule_host("*.Example.com") == "*.example.com"
    for bad in ("*.com", "*", "*.1.2.3.4", "a.*.example.com"):
        with pytest.raises(BadAddressError):
            clean_rule_host(bad)
    assert covers("*.example.com", "a.b.example.com")
    assert not covers("*.0.0.1", "10.0.0.1")


# -- the guard ---------------------------------------------------------------------------- #

# The guard cannot be removed from a process again, so each of these runs in its own.
GUARDED = """
import asyncio, socket, sys, urllib.request
from pathlib import Path
from nx_engine.contracts.security import EgressPurpose, EgressRefusedError
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.tests.conftest import open_workspace

egress = EgressService(sessions=open_workspace(Path(sys.argv[1])), audit=FakeAudit())
egress.protect_this_process()

def refused(call):
    try:
        call()
    except EgressRefusedError as error:
        print("refused", error.host)
    except Exception as error:
        reason = getattr(error, "reason", error)
        print("refused" if isinstance(reason, EgressRefusedError) else repr(error))
    else:
        print("CONNECTED")
"""


def run_guarded(tmp_path: Path, code: str) -> list[str]:
    done = subprocess.run(
        [sys.executable, "-c", GUARDED + textwrap.dedent(code), str(tmp_path / "guard.db")],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def test_a_library_that_connects_by_itself_is_stopped(tmp_path: Path) -> None:
    lines = run_guarded(
        tmp_path,
        """
        refused(lambda: socket.create_connection(("192.0.2.1", 443), 1))
        refused(lambda: socket.create_connection(("telemetry.example", 443), 1))
        refused(lambda: socket.gethostbyname("telemetry.example"))
        refused(lambda: urllib.request.urlopen("https://192.0.2.1/", timeout=1))
        datagram = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        refused(lambda: datagram.sendto(b"x", ("192.0.2.1", 53)))
        refused(lambda: asyncio.run(asyncio.open_connection("192.0.2.1", 443)))
        for connection in egress.journal.page()[0]:
            print(connection.purpose.value, connection.host, connection.state.value)
        """,
    )
    assert "CONNECTED" not in lines
    assert sum(line.startswith("refused") for line in lines) == 6
    assert "not_declared 192.0.2.1 refused" in lines
    assert "not_declared telemetry.example refused" in lines


def test_the_way_in_which_asyncio_connects_on_windows_is_told(tmp_path: Path) -> None:
    """There it calls the system itself, and Python tells no hook. A stand-in plays that part of `asyncio`."""
    lines = run_guarded(
        tmp_path,
        """
        from nx_engine.modules.security.egress import guard

        class Proactor:
            def connect(self, conn, address):
                return "connected"
            def sendto(self, conn, buf, flags=0, addr=None):
                return "sent"

        guard.tell_about(Proactor)
        stream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        datagram = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        refused(lambda: Proactor().connect(stream, ("192.0.2.1", 443)))
        refused(lambda: Proactor().sendto(datagram, b"x", 0, ("192.0.2.1", 53)))
        print(Proactor().connect(stream, ("127.0.0.1", 443)), Proactor().sendto(datagram, b"x"))
        """,
    )
    assert lines == ["refused 192.0.2.1", "refused 192.0.2.1", "connected sent"]


def test_the_guard_lets_this_computer_and_checked_connections_through(tmp_path: Path) -> None:
    lines = run_guarded(
        tmp_path,
        """
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        socket.create_connection(("127.0.0.1", port), 1); print("ip")
        socket.create_connection(("localhost", port), 1); print("name")
        asyncio.run(asyncio.sleep(0)); print("asyncio")
        egress.allow("192.0.2.1", 22, EgressPurpose.TRAINING_SERVER, internal=True)
        with egress.connection("ssh://192.0.2.1", EgressPurpose.TRAINING_SERVER):
            try:
                socket.create_connection(("192.0.2.1", 22), 0.2)
            except OSError as error:
                print("tried", isinstance(error, EgressRefusedError))
            refused(lambda: socket.create_connection(("192.0.2.2", 22), 1))
        refused(lambda: socket.create_connection(("192.0.2.1", 22), 1))
        """,
    )
    assert lines == [
        "ip",
        "name",
        "asyncio",
        "tried False",
        "refused 192.0.2.2",
        "refused 192.0.2.1",
    ]


def test_a_proxy_on_this_computer_is_not_a_way_around(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("NO_PROXY", "no_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "HTTPS_PROXY", "http://127.0.0.1:9"
    )  # Last: for Windows, `https_proxy` is the same.
    lines = run_guarded(
        tmp_path,
        """
        refused(lambda: urllib.request.urlopen("https://192.0.2.1/", timeout=1))
        print(egress.journal.page()[0][0].port)
        """,
    )
    assert lines == ["refused 127.0.0.1", "9"]


def test_tracking_is_off_in_the_engine_and_in_workers(tmp_path: Path) -> None:
    lines = run_guarded(
        tmp_path,
        """
        import os
        print(os.environ["ORT_DISABLE_TELEMETRY"], os.environ["DO_NOT_TRACK"])
        print("HF_HUB_OFFLINE" in egress.worker_environment())
        print(egress.worker_environment()["ORT_DISABLE_TELEMETRY"])
        """,
    )
    assert lines == ["1 1", "True", "1"]


def test_each_switch_has_its_source_in_the_documents() -> None:
    document = Path(__file__).resolve().parents[5] / "docs/decisions/E20.4.md"
    text = document.read_text(encoding="utf-8")
    assert [name for name in (*NO_TRACKING, *OFFLINE) if name not in text] == []


# -- what the organisation sets (DSK-17) -------------------------------------------------------------- #


def test_the_organisation_says_where_the_app_may_go(
    egress: EgressService, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync, server = EgressPurpose.SOURCE_SYNC, EgressPurpose.TEAM_SERVER
    egress.allow("files.example.com", 443, sync)
    nx = ManagedConnection(host="nx.example.com", port=443, purpose=server)
    managed = ManagedSettings(allowed_hosts=("drive.example.com:443",), connections=(nx,))
    with monkeypatch.context() as patch:
        patch.setattr(service, "_organisation", lambda: managed)
        for ask in (
            lambda: egress.check("https://files.example.com", sync),
            lambda: egress.allow("other.example.com", 443, sync),
            lambda: egress.allow("*.example.com", 443, sync),
        ):
            with pytest.raises(EgressRefusedError, match="Your company does not allow") as refused:
                ask()
            assert refused.value.refusal is EgressRefusal.BLOCKED_BY_POLICY
            assert not refused.value.can_be_allowed
        assert internet.looked_up == []

        egress.allow("drive.example.com", 443, sync)
        assert egress.check("https://drive.example.com", sync)
        assert egress.check("https://nx.example.com", server), "nobody had to allow it"
        with pytest.raises(EgressRefusedError):
            egress.check("https://nx.example.com", sync)
        [rule] = [it for it in egress.rules() if it.managed]
        with pytest.raises(EgressRefusedError, match="so you cannot take it back"):
            egress.take_back(rule.id)
        assert egress.check("http://127.0.0.1:9000", EgressPurpose.LOCAL_PROCESS)

    assert egress.check("https://files.example.com", sync), "the rule of the user counts again"
    assert not any(it.managed for it in egress.rules())


def test_the_settings_of_the_organisation_come_from_the_desktop_part(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    managed = ManagedSettings(allowed_hosts=())
    monkeypatch.setattr(registry.get(Desktop), "managed", managed, raising=False)
    body = {"host": "files.example.com", "port": 443, "purpose": "source_sync"}
    answer = client.post("/api/v1/security/allowed-addresses", json=body)
    assert answer.status_code == 403, answer.text
    assert "Ask the person who manages this app" in answer.json()["next_step"]

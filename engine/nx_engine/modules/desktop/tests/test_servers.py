"""Team servers. The server is a real engine behind the real login of `security`, in a process of its own.
See `team_server.py` in the tests of the app for what is played."""

from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from nx_engine import __version__
from nx_engine.contracts.desktop import (
    COPY_OF,
    AppTooOldError,
    Desktop,
    ServerAddressInvalidError,
    ServerSignedOutError,
    TeamServers,
)
from nx_engine.contracts.security import EgressPurpose, SecretState, Security
from nx_engine.core import host, registry
from nx_engine.fakes.desktop import CODE, SERVER, FakeTeamServers
from nx_engine.modules.desktop.servers import copies
from nx_engine.modules.desktop.servers.address import check_version, read_address
from nx_engine.modules.desktop.tests.certificates import make_certificate

BASE = "/api/v1/desktop/team-servers"
PROGRAM = Path(__file__).parents[5] / "apps/desktop/src/main/e2e/team_server.py"
KEY = "made-up-key-of-the-team"
IS_SEPARATE = "NX_TEST_POSTGRES_URL" in os.environ
"""Only PostgreSQL keeps the projects of different people apart."""


@dataclass(frozen=True)
class Played:
    """The other end of team_server.py."""

    process: subprocess.Popen[str]
    address: str
    certificate_file: str

    def order(self, line: str) -> str:
        cast(IO[str], self.process.stdin).write(f"{line}\n")
        cast(IO[str], self.process.stdin).flush()
        return str(json.loads(cast(IO[str], self.process.stdout).readline()))


@contextmanager
def played(*options: str) -> Iterator[Played]:
    with subprocess.Popen(
        [sys.executable, str(PROGRAM), *options],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=os.environ | {"PYTHONUTF8": "1"},
        text=True,
        encoding="utf-8",
    ) as process:
        line = cast(IO[str], process.stdout).readline()
        assert line, "the team server did not start, see its messages above"
        yield Played(process, **json.loads(line))
        cast(IO[str], process.stdin).close()


def trust(client: TestClient, certificate_file: str) -> None:
    """What the user can choose in the settings, for a company with an authority of its own."""
    body = {"certificate_file": certificate_file}
    assert client.patch("/api/v1/security/network-settings", json=body).status_code == 200


@pytest.fixture(scope="module")
def one_team() -> Iterator[Played]:
    with played() as server:
        yield server


@pytest.fixture(scope="module")
def one_other() -> Iterator[Played]:
    with played("--key", KEY) as server:
        yield server


@pytest.fixture
def team(one_team: Played, client: TestClient) -> Iterator[Played]:
    """A server where people sign in. This computer trusts the authority of its company."""
    trust(client, one_team.certificate_file)
    yield one_team
    one_team.order("back")
    one_team.order(f"version {__version__}")


@pytest.fixture
def other(one_other: Played, client: TestClient) -> Played:
    """A server with one key."""
    trust(client, one_other.certificate_file)
    return one_other


def add(client: TestClient, server: Played, name: str = "") -> str:
    answer = client.post(BASE, json={"address": server.address, "name": name})
    assert answer.status_code == 201, answer.text
    return str(answer.json()["id"])


def begin(client: TestClient, server_id: str, port: int | None = 4711) -> dict[str, Any]:
    found = client.get(f"{BASE}/{server_id}/logins").json()
    body = {"login_id": found["logins"][0]["id"], "port": port}
    answer = client.post(f"{BASE}/{server_id}/sign-in", json=body)
    assert answer.status_code == 200, answer.text
    return cast(dict[str, Any], answer.json())


def sign_in(client: TestClient, server: Played, server_id: str, person: str) -> dict[str, Any]:
    begun = begin(client, server_id)
    came = parse_qs(urlsplit(server.order(f"browser {person} {begun['url']}")).query)
    assert came["state"] == [begun["state"]]
    body = {"code": came["code"][0], "state": came["state"][0]}
    answer = client.post(f"{BASE}/{server_id}/sign-in/finish", json=body)
    assert answer.status_code == 200, answer.text
    return cast(dict[str, Any], answer.json())


def names(client: TestClient, server_id: str) -> set[str]:
    answer = client.get(f"{BASE}/{server_id}/api/v1/projects")
    assert answer.status_code == 200, answer.text
    return {it["name"] for it in answer.json()["items"]}


def stored(server_id: str) -> list[Path]:
    folder = host.workspace().folder / copies.FOLDER / server_id
    return [it for it in folder.rglob("*") if it.is_file()]


def problem(answer: Any, status: int, code: str) -> str:
    assert (answer.status_code, answer.json().get("code")) == (status, code), answer.text
    return str(answer.json()["detail"])


# -- the address and the version ----------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("typed", "read"),
    [
        ("nx.example.com", "https://nx.example.com"),
        ("  https://NX.example.com/projects/1?a=b#c ", "https://nx.example.com"),
        ("https://nx.example.com:443", "https://nx.example.com"),
        ("https://nx.example.com:8443/", "https://nx.example.com:8443"),
        ("https://münchen.example.com", "https://xn--mnchen-3ya.example.com"),
        ("http://localhost:8000", "http://localhost:8000"),
        ("https://[2001:db8::1]:8443", "https://[2001:db8::1]:8443"),
    ],
)
def test_an_address_as_people_type_it(typed: str, read: str) -> None:
    assert read_address(typed) == read


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "https://",
        "http://nx.example.com",
        "ftp://nx.example.com",
        "file:///etc/passwd",
        "https://user:word@nx.example.com",
        "https://nx.example.com:99999",
        "https://nx example.com",
        "https://nx%2eexample.com",
    ],
)
def test_what_is_no_address(typed: str) -> None:
    with pytest.raises(ServerAddressInvalidError):
        read_address(typed)


@pytest.mark.parametrize(
    ("server", "oldest", "app", "works"),
    [
        ("1.4.0", None, "1.4.7", True),
        ("1.4.7", None, "1.4.0", True),  # the last number changes nothing that a screen sees
        ("1.4.0", None, "1.5.0", True),
        ("1.5.0", None, "1.4.9", False),
        ("2.0.0", None, "1.9.0", False),
        ("1.10.0", None, "1.9.0", False),
        ("2.0.0", "1.8.0", "1.9.0", True),  # the server knows better
        ("1.4.0", "1.4.3", "1.4.2", False),
        ("1.5.0", "soon", "1.4.0", False),
    ],
)
def test_which_versions_fit_together(
    server: str, oldest: str | None, app: str, works: bool
) -> None:
    if works:
        check_version(server, oldest, app)
        return
    with pytest.raises(AppTooOldError) as raised:
        check_version(server, oldest, app)
    assert app in raised.value.detail


# -- adding a server --------------------------------------------------------------------------------- #


def test_look_first_and_then_add(client: TestClient, team: Played) -> None:
    egress = registry.get(Security).egress
    before = list(egress.rules())
    found = client.post(f"{BASE}/look", json={"address": f"{team.address}/projects"}).json()
    assert (found["address"], found["version"]) == (team.address, __version__)
    assert (found["sign_in"], found["needs_setup"]) == ("people", False)
    assert [it["name"] for it in found["logins"]] == ["Sample login"]
    assert list(egress.rules()) == before  # looking leaves no permission
    server_id = add(client, team, "  Sample \n team ")
    (server,) = client.get(BASE).json()["items"]
    assert (server["id"], server["name"], server["is_signed_in"]) == (
        server_id,
        "Sample team",
        False,
    )
    assert len(egress.rules()) == len(before) + 1
    again = client.post(BASE, json={"address": team.address, "name": "Twice"})
    assert "Sample team" in problem(again, 409, "desktop.server_known")
    assert client.delete(f"{BASE}/{server_id}").status_code == 204
    assert client.get(BASE).json()["items"] == []
    assert list(egress.rules()) == before


def test_a_permission_of_the_user_stays(client: TestClient, other: Played) -> None:
    from nx_engine.modules.desktop.servers.calls import PURPOSE

    egress, port = registry.get(Security).egress, int(other.address.rpartition(":")[2])
    mine = egress.allow("localhost", port, PURPOSE, internal=True, note="Mine")
    client.post(f"{BASE}/look", json={"address": other.address})
    client.delete(f"{BASE}/{add(client, other)}")
    assert mine.id in {rule.id for rule in egress.rules()}


def test_a_newer_server_asks_for_an_update_of_the_app(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    team.order("version 99.1.0")
    detail = problem(client.get(f"{BASE}/{server_id}/logins"), 409, "desktop.app_too_old")
    assert "99.1.0" in detail
    assert __version__ in detail


def test_something_else_answers(client: TestClient, team: Played) -> None:
    team.order("version hello")
    answer = client.post(f"{BASE}/look", json={"address": team.address})
    problem(answer, 422, "desktop.not_a_team_server")


def test_nothing_answers(client: TestClient) -> None:
    with socket.socket() as taken:  # bound, but nobody listens
        taken.bind(("127.0.0.1", 0))
        address = f"https://localhost:{taken.getsockname()[1]}"
        answer = client.post(f"{BASE}/look", json={"address": address})
    problem(answer, 503, "desktop.server_away")
    assert registry.get(Security).egress.rules() == []


def test_an_address_inside_the_network_needs_a_yes(client: TestClient) -> None:
    answer = client.post(f"{BASE}/look", json={"address": "https://10.0.0.5"})
    assert "10.0.0.5" in problem(answer, 403, "desktop.server_internal")


@contextmanager
def with_certificate(folder: Path, **options: Any) -> Iterator[tuple[str, Path]]:
    """Something that offers this certificate. Nobody gets further than that."""
    server_file, company_file = make_certificate(folder, **options)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(server_file)
    listener = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            try:
                context.wrap_socket(connection, server_side=True).close()
            except OSError:
                connection.close()

    thread = threading.Thread(target=answer)
    thread.start()
    try:
        yield f"https://localhost:{listener.getsockname()[1]}", company_file
    finally:
        listener.shutdown(socket.SHUT_RDWR)
        listener.close()
        thread.join(5)


@pytest.mark.parametrize(
    ("options", "is_known", "says"),
    [
        ({}, False, "an authority that this computer does not know"),
        ({"ends_in": timedelta(days=-1)}, True, "has expired"),
        ({"names": ("other.example.com",)}, True, "belongs to another name"),
    ],
)
def test_a_certificate_that_is_not_right(
    client: TestClient, tmp_path: Path, options: dict[str, Any], is_known: bool, says: str
) -> None:
    with with_certificate(tmp_path / "certificate", **options) as (address, company_file):
        if is_known:
            trust(client, str(company_file))
        answer = client.post(f"{BASE}/look", json={"address": address})
    assert says in problem(answer, 503, "desktop.server_certificate")
    if not is_known:
        assert "ask IT to install its certificate" in answer.json()["next_step"]


# -- signing in ------------------------------------------------------------------------------------------ #


def test_people_see_only_their_projects(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    problem(client.get(f"{BASE}/{server_id}/api/v1/projects"), 401, "desktop.server_signed_out")
    ana = sign_in(client, team, server_id, "ana")
    assert (ana["is_signed_in"], ana["person"]) == (True, "Ana Diaz")
    assert datetime.fromisoformat(ana["ends_at"]) > datetime.now(UTC)
    assert names(client, server_id) == {"Claims", "Payments"}
    assert client.post(f"{BASE}/{server_id}/sign-out").json() == {"ended_there": True}
    ben = sign_in(client, team, server_id, "ben")
    assert ben["person"] == "Ben Osei"
    if IS_SEPARATE:
        assert names(client, server_id) == {"Claims"}


def test_the_sign_in_is_kept_only_in_the_secret_store(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    sign_in(client, team, server_id, "ana")
    security = registry.get(Security)
    token = registry.get(Desktop).servers.token(server_id)  # type: ignore[attr-defined]
    assert token
    assert [it.name for it in security.secrets.list()] == [f"desktop/{server_id}/session"]
    everything = client.get(BASE).text + client.get(f"{BASE}/{server_id}/logins").text
    assert token not in everything
    client.post(f"{BASE}/{server_id}/sign-out")
    assert security.secrets.list() == []


def test_a_code_that_the_user_copies(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    begun = begin(client, server_id, port=None)
    code = team.order(f"browser ana {begun['url']}")
    path = f"{BASE}/{server_id}/sign-in/finish"
    # A slip of the pen does not end it.
    assert client.post(path, json={"code": "wrong"}).status_code >= 400
    done = client.post(path, json={"code": f"  {code} "})
    assert done.json()["person"] == "Ana Diaz", done.text
    problem(client.post(path, json={"code": code}), 409, "desktop.sign_in_over")


def test_an_answer_that_nobody_asked_for(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    path = f"{BASE}/{server_id}/sign-in/finish"
    problem(client.post(path, json={"code": "a", "state": "b"}), 409, "desktop.sign_in_over")
    begun = begin(client, server_id)
    problem(client.post(path, json={"code": "a", "state": "b"}), 409, "desktop.sign_in_over")
    # A second start makes the answer of the first one worthless.
    begin(client, server_id)
    old = {"code": "a", "state": begun["state"]}
    problem(client.post(path, json=old), 409, "desktop.sign_in_over")


def test_signing_in_again_before_the_time_is_over(client: TestClient, team: Played) -> None:
    team.order("end sessions")
    server_id = add(client, team)
    first = sign_in(client, team, server_id, "ana")
    names(client, server_id)
    kept = stored(server_id)
    again = sign_in(client, team, server_id, "ana")
    assert again["person_id"] == first["person_id"]
    assert stored(server_id) == kept
    page = f"{BASE}/{server_id}/api/v1/security/sessions"
    # The first session is over on the server too.
    assert [it["is_this_one"] for it in client.get(page).json()] == [True]
    other = sign_in(client, team, server_id, "ben")
    assert other["person_id"] != first["person_id"]
    assert stored(server_id) == []


def test_somebody_without_a_role(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    begun = begin(client, server_id)
    assert "code=" not in team.order(f"browser eve {begun['url']}")
    assert client.get(BASE).json()["items"][0]["is_signed_in"] is False


def test_an_emergency_code_when_the_login_does_not_work(client: TestClient, team: Played) -> None:
    server_id, code = add(client, team), team.order("emergency code")
    path = f"{BASE}/{server_id}/emergency"
    body = {"code": code, "name": "Kim Roth", "why": "The login service is down."}
    assert client.post(path, json=body | {"code": "wrong"}).status_code >= 400
    done = client.post(path, json=body)
    assert done.json()["person"].startswith("Kim Roth"), done.text
    assert names(client, server_id) >= {"Claims"}
    (kept,) = registry.get(Security).secrets.list()
    assert kept.state is SecretState.SESSION_ONLY


def test_a_sign_in_that_this_computer_does_not_have(client: TestClient, team: Played) -> None:
    """After a restart with a sign-in for one session, or with a backup of another computer."""
    server_id = add(client, team)
    sign_in(client, team, server_id, "ana")
    registry.get(Security).secrets.delete(f"desktop/{server_id}/session")
    assert client.get(BASE).json()["items"][0]["is_signed_in"] is False
    answer = client.get(f"{BASE}/{server_id}/api/v1/projects")
    problem(answer, 401, "desktop.server_signed_out")


def test_a_server_with_one_key(client: TestClient, other: Played) -> None:
    server_id = add(client, other)
    assert client.get(BASE).json()["items"][0]["sign_in"] == "key"
    path = f"{BASE}/{server_id}/key"
    for wrong in ("something else", "no-such-key", "schlüssel"):
        problem(client.post(path, json={"key": wrong}), 403, "desktop.server_key_refused")
    assert client.post(path, json={"key": f" {KEY}\n"}).json()["is_signed_in"] is True
    assert client.get(f"{BASE}/{server_id}/api/v1/projects").status_code == 200


def test_the_code_for_the_first_setup(client: TestClient) -> None:
    with played("--new") as server:
        trust(client, server.certificate_file)
        found = client.post(f"{BASE}/look", json={"address": server.address}).json()
        assert (found["needs_setup"], found["logins"]) == (True, [])
        server_id = add(client, server)
        path = f"{BASE}/{server_id}/key"
        problem(client.post(path, json={"key": "wrong"}), 403, "desktop.server_key_refused")
        done = client.post(path, json={"key": server.order("setup code")})
        assert done.json()["is_signed_in"] is True, done.text
        (kept,) = registry.get(Security).secrets.list()
        assert kept.state is SecretState.SESSION_ONLY
        settings = client.get(f"{BASE}/{server_id}/api/v1/security/identity")
        assert settings.json()["setup_is_open"] is True


# -- the end of a sign-in ----------------------------------------------------------------------------------- #


@pytest.mark.parametrize("why", ["end sessions", "take access"])
def test_the_server_ends_the_session(client: TestClient, one_team: Played, why: str) -> None:
    trust(client, one_team.certificate_file)
    server_id = add(client, one_team)
    sign_in(client, one_team, server_id, "ben")
    assert "Claims" in names(client, server_id)
    assert stored(server_id)
    one_team.order(why)
    answer = client.get(f"{BASE}/{server_id}/api/v1/projects")
    if why == "take access":
        one_team.order("give access")
    detail = problem(answer, 401, "desktop.server_signed_out")
    assert ("no role on this server any more" in detail) == (why == "take access")
    assert client.get(BASE).json()["items"][0]["is_signed_in"] is False
    assert stored(server_id) == []
    assert registry.get(Security).secrets.list() == []


def test_signing_out_without_a_network(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    sign_in(client, team, server_id, "ana")
    names(client, server_id)
    team.order("away")
    assert client.post(f"{BASE}/{server_id}/sign-out").json() == {"ended_there": False}
    assert stored(server_id) == []
    assert registry.get(Security).secrets.list() == []


# -- passing requests on --------------------------------------------------------------------------------------- #


def test_reading_goes_on_without_a_network(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    sign_in(client, team, server_id, "ana")
    page = f"{BASE}/{server_id}/api/v1/projects"
    fresh = client.get(page)
    assert COPY_OF not in fresh.headers
    team.order("away")
    copy = client.get(page)
    assert (copy.status_code, copy.json()) == (200, fresh.json())
    age = datetime.now(UTC) - datetime.fromisoformat(copy.headers[COPY_OF])
    assert timedelta(0) <= age < timedelta(minutes=1)
    problem(client.get(f"{page}?limit=1"), 503, "desktop.server_away")  # never read before
    body = {"name": "New", "business_unit": "Sample unit", "owner_name": "Sample Owner"}
    problem(client.post(page, json=body), 503, "desktop.server_away")
    team.order("back")
    assert COPY_OF not in client.get(page).headers


def test_a_copy_is_encrypted_and_gets_too_old(
    client: TestClient, team: Played, monkeypatch: pytest.MonkeyPatch
) -> None:
    server_id = add(client, team)
    sign_in(client, team, server_id, "ana")
    page = f"{BASE}/{server_id}/api/v1/projects"
    assert "Payments" in client.get(page).text
    (file,) = stored(server_id)
    assert b"Payments" not in file.read_bytes()
    team.order("away")
    monkeypatch.setattr(copies, "KEEP_FOR", 0)
    problem(client.get(page), 503, "desktop.server_away")


def test_changes_and_refusals_come_as_the_server_says_them(
    client: TestClient, team: Played
) -> None:
    server_id = add(client, team)
    sign_in(client, team, server_id, "ben")
    page = f"{BASE}/{server_id}/api/v1/projects"
    body = {"name": "Mine", "business_unit": "Sample unit", "owner_name": "Sample Owner"}
    refused = client.post(page, json=body)
    assert (refused.status_code, refused.json()["code"]) == (403, "security.right_required")
    assert refused.headers["content-type"] == "application/problem+json"
    client.post(f"{BASE}/{server_id}/sign-out")
    sign_in(client, team, server_id, "ana")
    made = client.post(page, json=body)
    assert made.status_code == 201, made.text
    gone = client.get(f"{page}/{made.json()['id']}")
    assert gone.json()["name"] == "Mine"


def test_two_servers_stay_apart(client: TestClient, team: Played, other: Played) -> None:
    both = Path(team.certificate_file).with_name("both.pem")
    both.write_text(
        "\n".join(Path(it.certificate_file).read_text("ascii") for it in (team, other)), "ascii"
    )
    trust(client, str(both))
    first, second = add(client, team, "One"), add(client, other, "Two")
    sign_in(client, team, first, "ana")
    client.post(f"{BASE}/{second}/key", json={"key": KEY})
    assert {"Claims", "Payments"} <= names(client, first)
    assert not {"Claims", "Payments"} & names(client, second)
    client.post(f"{BASE}/{first}/sign-out")
    assert stored(first) == []
    assert stored(second)
    assert [it["is_signed_in"] for it in client.get(BASE).json()["items"]] == [False, True]
    assert names(client, second) is not None


@pytest.mark.skipif(sys.platform != "linux", reason="needs a list that a test can change")
def test_the_list_of_the_system_counts(
    client: TestClient, one_team: Played, monkeypatch: pytest.MonkeyPatch
) -> None:
    address = {"address": one_team.address}
    problem(client.post(f"{BASE}/look", json=address), 503, "desktop.server_certificate")
    # OpenSSL reads the list of the system from here, https://docs.openssl.org/3.5/man7/openssl-env/
    monkeypatch.setenv("SSL_CERT_FILE", one_team.certificate_file)
    assert client.post(f"{BASE}/look", json=address).status_code == 200


def test_an_authority_that_was_added_later_counts_at_once(
    client: TestClient, team: Played, other: Played
) -> None:
    trust(client, team.certificate_file)
    first = add(client, team)
    sign_in(client, team, first, "ana")
    names(client, first)
    trust(client, other.certificate_file)
    second = add(client, other)
    client.post(f"{BASE}/{second}/key", json={"key": KEY})
    body = {"name": "Added", "business_unit": "Sample unit", "owner_name": "Sample Owner"}
    page = f"{BASE}/{second}/api/v1/projects"
    assert client.post(page, json=body).status_code == 201
    assert "Added" in names(client, second)


def test_a_client_for_jobs(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    servers = registry.get(Desktop).servers
    with pytest.raises(ServerSignedOutError):
        servers.client(server_id)
    sign_in(client, team, server_id, "ana")
    with servers.client(server_id) as signed_in:
        assert signed_in.get("/api/v1/projects").status_code == 200


def test_it_is_in_the_activity_log(client: TestClient, team: Played) -> None:
    server_id = add(client, team)
    sign_in(client, team, server_id, "ana")
    client.delete(f"{BASE}/{server_id}")
    noted = [
        it["action"]
        for it in client.get("/api/v1/security/activity").json()["items"]
        if it["object_id"] == server_id
    ]
    wanted = ["server_removed", "server_signed_out", "server_signed_in", "server_added"]
    assert noted == [f"desktop.{it}" for it in wanted]


def test_an_unknown_server(client: TestClient) -> None:
    unknown = "01900000-0000-7000-8000-000000000001"
    calls: list[Callable[[], Any]] = [
        lambda: client.get(f"{BASE}/{unknown}/logins"),
        lambda: client.get(f"{BASE}/{unknown}/api/v1/projects"),
        lambda: client.delete(f"{BASE}/{unknown}"),
    ]
    for call in calls:
        problem(call(), 404, "desktop.server_not_found")


def test_the_purpose_is_known() -> None:
    from nx_engine.modules.desktop.servers.calls import PURPOSE

    assert PURPOSE in EgressPurpose


def test_the_stand_in_fits() -> None:
    fake = FakeTeamServers()
    assert isinstance(fake, TeamServers)
    server = fake.add(SERVER, "Sample")
    with pytest.raises(ServerSignedOutError):
        fake.client(server.id)
    begun = fake.begin_sign_in(server.id, "sample", port=None)
    assert fake.finish_sign_in(server.id, CODE, begun.state).person == "Ana Diaz"
    fake.respond = lambda request: httpx.Response(200, json={"path": request.url.path})
    with fake.client(server.id) as client:
        assert client.get("/api/v1/projects").json() == {"path": "/api/v1/projects"}

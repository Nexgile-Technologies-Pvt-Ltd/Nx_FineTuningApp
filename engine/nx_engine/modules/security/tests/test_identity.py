"""The login of the team server, with two made-up login services (`login_services.py`)."""

from __future__ import annotations

import base64
import secrets
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient
from lxml import etree
from signxml.algorithms import DigestAlgorithm, SignatureMethod
from starlette.types import ASGIApp, Receive, Scope, Send

from nx_engine.contracts.security import AuditFilter, AuditResult
from nx_engine.core import db
from nx_engine.core.api import create_app
from nx_engine.core.host import Host
from nx_engine.core.settings import Settings
from nx_engine.modules.security.identity import gate
from nx_engine.modules.security.identity.oidc import challenge_of
from nx_engine.modules.security.service import Gate, SecurityService, for_workspace
from nx_engine.modules.security.tests.internet import Internet
from nx_engine.modules.security.tests.login_services import (
    KEY,
    NAMES,
    OTHER_KEY,
    SAML,
    OidcService,
    SamlService,
    make_certificate,
)

API = "/api/v1/security"
SETUP_CODE = "made-up-setup-code-0123456789"
ADDRESS = "https://nx.example.com"
CLAIMS = "01900000-0000-7000-8000-000000000001"
"""The ID of a project."""


class Token:
    """Plays the change of the core in #29: behind the gate there is no one-time token."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = [it for it in scope["headers"] if it[0] not in (b"authorization", b"host")]
            headers += [
                (b"authorization", f"Bearer {self._token}".encode()),
                (b"host", b"127.0.0.1:80"),
            ]
            scope = {**scope, "headers": headers}
        await self._app(scope, receive, send)


class Server:
    """The team server, and what an app and a browser do with it."""

    def __init__(self, client: TestClient, oidc: OidcService, saml: SamlService) -> None:
        self.client = client
        self.oidc = oidc
        self.saml = saml
        self.late = timedelta()
        self.security: SecurityService = for_workspace()
        identity = self.security.identity
        clock = lambda: datetime.now(UTC) + self.late  # noqa: E731
        identity.now = identity.sessions._now = identity.sign_ins._now = clock

    def call(self, method: str, path: str, token: str | None = None, **more: Any) -> Any:
        headers = {"authorization": f"Bearer {token}"} if token else {}
        return self.client.request(
            method, f"{API}{path}", headers=headers, follow_redirects=False, **more
        )

    def set_up(self, method: str, path: str, body: Any = None) -> Any:
        answer = self.call(method, path, SETUP_CODE, json=body)
        assert answer.is_success, answer.text
        return answer.json() if answer.content else None

    def add_oidc(self, **more: Any) -> str:
        body = {
            "name": "Sample login", "issuer": self.oidc.issuer, "client_id": self.oidc.client_id,
            "client_secret": self.oidc.client_secret, **more,
        }  # fmt: skip
        return str(self.set_up("POST", "/identity/providers/oidc", body)["id"])

    def add_saml(self) -> str:
        body = {"name": "Sample SAML", "metadata": self.saml.metadata()}
        return str(self.set_up("POST", "/identity/providers/saml", body)["id"])

    def give(self, provider: str, group: str, role: str, project: str | None = None) -> str:
        body = {"provider_id": provider, "group": group, "role": role, "project_id": project}
        return str(self.set_up("POST", "/identity/role-rules", body)["id"])

    def begin(self, provider: str, port: int | None = 50123) -> tuple[str, str]:
        """Returns where the browser goes, and the secret of the app."""
        verifier = secrets.token_urlsafe(48)
        query = {"provider": provider, "challenge": challenge_of(verifier), "state": "app-state"}
        if port:
            query["port"] = str(port)
        answer = self.call("GET", "/sign-in/start", params=query)
        assert answer.status_code == 302, answer.text
        return answer.headers["location"], verifier

    def bring_back(self, form: dict[str, str]) -> Any:
        if "SAMLResponse" in form:
            return self.call("POST", "/sign-in/saml/answer", data=form)
        return self.call("GET", "/sign-in/oidc/answer", params=form)

    def exchange(self, answer: Any, verifier: str) -> Any:
        assert answer.status_code == 303, answer.text
        place = urlsplit(answer.headers["location"])
        assert (place.scheme, place.netloc, place.path) == ("http", "127.0.0.1:50123", "/signed-in")
        found = parse_qs(place.query)
        assert found["state"] == ["app-state"]
        body = {"code": found["code"][0], "verifier": verifier, "device": "Laptop of Ana"}
        return self.call("POST", "/sign-in/exchange", json=body)

    def sign_in(self, provider: str, subject: str) -> str:
        url, verifier = self.begin(provider)
        answer = self.exchange(self.bring_back(self.oidc.sign_in(url, subject)), verifier)
        assert answer.status_code == 200, answer.text
        return str(answer.json()["token"])

    def log(self, action: str) -> list[Any]:
        found = self.security.audit.search(AuditFilter(action=action)).entries
        return list(reversed(found))

    def refusals(self) -> list[object]:
        entries = self.log("security.sign_in_refused")
        assert all(it.result is AuditResult.REFUSED for it in entries)
        return [it.details["reason"] for it in entries]


@pytest.fixture(scope="module")
def _internet(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Internet]:
    internet = Internet(tmp_path_factory.mktemp("internet"))
    yield internet
    internet.close()


@pytest.fixture
def server(
    settings: Settings, _internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Server]:
    monkeypatch.setenv("NX_TEST_SECRET_STORE", "memory")
    monkeypatch.setenv("NX_SETUP_CODE", SETUP_CODE)
    monkeypatch.setattr(Host, "mode", "server", raising=False)
    oidc = OidcService()
    _internet.respond = oidc.respond
    _internet.play(monkeypatch)
    app = create_app(settings)
    guarded = Gate(Token(app, settings.token), always_open=("/api/v1/core/health",))
    with TestClient(guarded, ADDRESS) as client:
        security = for_workspace()
        monkeypatch.setattr(security.egress, "_look_up", _internet.look_up, raising=True)
        security.egress.set_certificate_file(str(_internet.certificate_file))
        opened = Server(client, oidc, SamlService())
        opened.set_up("PUT", "/identity/address", {"address": f"{ADDRESS}/"})
        yield opened


@pytest.fixture
def oidc(server: Server) -> str:
    """The ID of the OIDC provider, with a rule for each kind of person."""
    provider = server.add_oidc()
    server.give(provider, "nx-admins", "admin")
    server.give(provider, "claims-builders", "builder", CLAIMS)
    server.oidc.add(
        "ana-1", name="Ana Diaz", email="ana@example.com", groups=["nx-admins"], amr=["pwd", "mfa"]
    )
    server.oidc.add("ben-2", name="Ben Osei", email="ben@example.com", groups=["claims-builders"])
    server.oidc.add("eve-3", name="Eve", email="eve@example.com", groups=["canteen"])
    return provider


@pytest.fixture
def saml(server: Server) -> str:
    provider = server.add_saml()
    server.give(provider, "nx-admins", "admin")
    return provider


# -- the way in ------------------------------------------------------------------------------ #


def test_sign_in_with_oidc(server: Server, oidc: str) -> None:
    token = server.sign_in(oidc, "ana-1")
    me = server.call("GET", "/session", token).json()
    assert me["name"] == "Ana Diaz"
    assert me["grants"] == [{"role": "admin", "project_id": None}]
    [entry] = server.log("security.signed_in")
    assert entry.actor.name == "Ana Diaz"
    assert entry.actor.id == me["person_id"]
    assert entry.details["how"] == "pwd mfa"
    assert entry.details["device"] == "Laptop of Ana"
    # Everything that the person does from now on has their name and their ID.
    assert server.call("PUT", "/identity/address", token, json={"address": ADDRESS}).is_success
    changed = server.log("security.server_address_changed")[-1]
    assert (changed.actor.name, changed.actor.id) == ("Ana Diaz", me["person_id"])
    assert server.security.audit.verify().intact


@pytest.mark.parametrize("signs", ["assertion", "answer", "both"])
def test_sign_in_with_saml(server: Server, saml: str, signs: str) -> None:
    server.saml.signs = signs
    url, verifier = server.begin(saml)
    form = server.saml.sign_in(
        url, "ana-1", groups=["nx-admins", "all"], name=["Ana Díaz"], email=["ana@example.com"]
    )
    answer = server.exchange(server.bring_back(form), verifier)
    assert answer.json()["name"] == "Ana Díaz"
    # The provider wanted the session to end after four hours, which is sooner than our eight.
    left = datetime.fromisoformat(answer.json()["ends_at"]) - datetime.now(UTC)
    assert timedelta(hours=3, minutes=59) < left <= timedelta(hours=4)


def test_a_person_can_copy_the_code_by_hand(server: Server, oidc: str) -> None:
    url, verifier = server.begin(oidc, port=None)
    page = server.bring_back(server.oidc.sign_in(url, "ana-1"))
    assert page.status_code == 200
    assert "default-src 'none'" in page.headers["content-security-policy"]
    code = page.text.partition("<code>")[2].partition("</code>")[0]
    body = {"code": f" {code}\n", "verifier": verifier, "device": "Laptop"}
    assert server.call("POST", "/sign-in/exchange", json=body).status_code == 200


def test_names_cannot_put_a_script_on_the_page(server: Server, oidc: str) -> None:
    server.oidc.add("mal-4", name="<script>alert(1)</script>", groups=["nx-admins"])
    url, _ = server.begin(oidc, port=None)
    page = server.bring_back(server.oidc.sign_in(url, "mal-4"))
    assert "<script" not in page.text


# -- who gets no access ------------------------------------------------------------------------ #


def test_a_user_without_access_is_refused_and_the_log_says_why(server: Server, oidc: str) -> None:
    url, _ = server.begin(oidc)
    page = server.bring_back(server.oidc.sign_in(url, "eve-3"))
    assert page.status_code == 403
    assert "You signed in as Eve, but you have no role on this server." in page.text
    [entry] = server.log("security.sign_in_refused")
    assert entry.details == {"reason": "no_role", "email": "eve@example.com", "group_count": 1}
    assert entry.actor.name == "Eve"


def test_no_route_answers_without_a_session(server: Server, oidc: str) -> None:
    token = server.sign_in(oidc, "ana-1")
    paths = server.client.get("/api/v1/openapi.json", headers={"authorization": f"Bearer {token}"})
    server.client.cookies.clear()
    count = 0
    for path, methods in paths.json()["paths"].items():
        if path.startswith(f"{API}/sign-in") or path == "/api/v1/core/health":
            continue
        for method in methods:
            for wrong in (None, "nxs_made-up", server.security.workspace_id):
                headers = {"authorization": f"Bearer {wrong}"} if wrong else {}
                answer = server.client.request(method, path, headers=headers)
                assert answer.status_code == 401, f"{method} {path}"
                assert answer.json()["code"] == "security.signed_out"
                count += 1
    assert count > 300


# -- sessions ------------------------------------------------------------------------------------ #


def test_a_session_ends(server: Server, oidc: str) -> None:
    token = server.sign_in(oidc, "ana-1")
    for _ in range(9):  # used every 50 minutes, so only the longest time counts
        server.late += timedelta(minutes=50)
        assert server.call("GET", "/session", token).status_code == 200
    server.late = timedelta(hours=8, minutes=1)
    answer = server.call("GET", "/session", token)
    assert answer.status_code == 401
    assert answer.json()["detail"] == "Your session has ended."


def test_whoever_is_removed_at_the_provider_is_out_after_the_set_time(
    server: Server, oidc: str
) -> None:
    ana = server.sign_in(oidc, "ana-1")
    limits = {"longest_minutes": 60, "idle_minutes": 30}
    assert server.call("PUT", "/identity/limits", ana, json=limits).status_code == 204
    ben = server.sign_in(oidc, "ben-2")
    server.oidc.people["ben-2"]["groups"] = []  # the company removes Ben
    for minutes in (25, 50):
        server.late = timedelta(minutes=minutes)
        assert server.call("GET", "/session", ben).status_code == 200
    server.late = timedelta(minutes=60)
    assert server.call("GET", "/session", ben).status_code == 401
    url, _ = server.begin(oidc)
    assert server.bring_back(server.oidc.sign_in(url, "ben-2")).status_code == 403


def test_a_session_without_use_ends_sooner(server: Server, oidc: str) -> None:
    token = server.sign_in(oidc, "ana-1")
    server.late = timedelta(minutes=59)
    # What the app asks by itself is not use.
    background = {"authorization": f"Bearer {token}", gate.BACKGROUND: "1"}
    assert server.client.get(f"{API}/session", headers=background).status_code == 200
    server.late = timedelta(minutes=61)
    assert server.call("GET", "/session", token).status_code == 401


def test_sign_out_here_and_everywhere(server: Server, oidc: str) -> None:
    first, second, ben = (server.sign_in(oidc, who) for who in ("ana-1", "ana-1", "ben-2"))
    listed = server.call("GET", "/sessions", first).json()
    assert [it["is_this_one"] for it in listed] == [False, True]
    assert server.call("DELETE", "/session", second).status_code == 204
    assert server.call("GET", "/session", second).status_code == 401
    third = server.sign_in(oidc, "ana-1")
    assert server.call("DELETE", "/sessions", first).status_code == 204
    assert [server.call("GET", "/session", it).status_code for it in (first, third, ben)] == [
        401, 401, 200,
    ]  # fmt: skip
    assert server.log("security.signed_out_everywhere")[0].details["session_count"] == 2


def test_whoever_loses_the_last_role_is_out_at_once(server: Server, oidc: str) -> None:
    ben = server.sign_in(oidc, "ben-2")
    ana = server.sign_in(oidc, "ana-1")
    rules = server.call("GET", "/identity", ana).json()["role_rules"]
    rule = next(it for it in rules if it["group"] == "claims-builders")
    assert server.call("DELETE", f"/identity/role-rules/{rule['id']}", ana).status_code == 204
    answer = server.call("GET", "/session", ben)
    assert answer.status_code == 401
    assert "no role" in answer.json()["detail"]
    assert server.log("security.session_ended")[0].actor.name == "Ben Osei"


# -- first setup ---------------------------------------------------------------------------------- #


def test_the_first_setup_closes_when_an_admin_has_signed_in(server: Server, oidc: str) -> None:
    assert server.call("GET", "/activity", SETUP_CODE).status_code == 403  # only the login
    assert server.call("GET", "/sign-in").json()["setup_is_open"]
    server.sign_in(oidc, "ben-2")  # not an admin
    assert server.call("GET", "/identity", SETUP_CODE).status_code == 200
    ana = server.sign_in(oidc, "ana-1")
    assert server.call("GET", "/identity", SETUP_CODE).status_code == 401
    assert not server.call("GET", "/sign-in").json()["setup_is_open"]
    assert len(server.log("security.setup_closed")) == 1
    assert server.log("security.provider_added")[0].actor.name == "First setup"
    assert server.call("GET", "/identity", ana).status_code == 200


@pytest.mark.parametrize("code", ["", "too-short", SETUP_CODE[:-1]])
def test_a_wrong_setup_code_opens_nothing(
    server: Server, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    assert server.call("GET", "/identity", code or "x").status_code == 401
    monkeypatch.setenv("NX_SETUP_CODE", code)
    if len(code) < 24:  # also when the server itself was given a weak one
        assert server.call("GET", "/identity", code or "x").status_code == 401


def test_the_last_admin_cannot_be_removed(server: Server, oidc: str) -> None:
    ana = server.sign_in(oidc, "ana-1")
    found = server.call("GET", "/identity", ana).json()
    rule = next(it for it in found["role_rules"] if it["role"] == "admin")
    answer = server.call("DELETE", f"/identity/role-rules/{rule['id']}", ana)
    assert (answer.status_code, answer.json()["code"]) == (403, "security.last_admin_required")
    answer = server.call("DELETE", f"/identity/providers/{oidc}", ana)
    assert answer.json()["code"] == "security.last_admin_required"


def test_the_desktop_app_needs_no_login(client: TestClient) -> None:
    assert client.get(f"{API}/activity").status_code == 200
    for path in ("/sign-in", "/session", "/sessions", "/identity"):
        answer = client.get(f"{API}{path}")
        assert (answer.status_code, answer.json()["code"]) == (404, "security.login_not_available")
    entry = for_workspace().audit.record("projects.created", "project", "p")
    assert (entry.actor.name, entry.actor.id) == ("Local user", "")


# -- corner cases ----------------------------------------------------------------------------------- #


def test_the_provider_is_down(server: Server, oidc: str) -> None:
    token = server.sign_in(oidc, "ana-1")
    url, _ = server.begin(oidc)
    form = server.oidc.sign_in(url, "ben-2")
    server.oidc.is_down = True
    assert server.call("GET", "/session", token).status_code == 200  # open sessions go on
    page = server.bring_back(form)
    assert page.status_code == 403
    assert "error 503" in page.text
    assert server.refusals() == ["provider_down"]


def test_the_same_mail_address_at_two_providers_is_two_users(server: Server, oidc: str) -> None:
    saml = server.add_saml()
    server.give(saml, "nx-admins", "viewer")
    ana = server.call("GET", "/session", server.sign_in(oidc, "ana-1")).json()
    url, verifier = server.begin(saml)
    # Even the ID that the provider uses is the same.
    form = server.saml.sign_in(url, "ana-1", groups=["nx-admins"], email=["ana@example.com"])
    token = server.exchange(server.bring_back(form), verifier).json()["token"]
    other = server.call("GET", "/session", token).json()
    assert other["person_id"] != ana["person_id"]
    assert other["grants"] == [{"role": "viewer", "project_id": None}]


@pytest.mark.parametrize("kind", ["oidc", "saml"])
def test_an_answer_is_good_only_once(server: Server, oidc: str, saml: str, kind: str) -> None:
    if kind == "oidc":
        url, verifier = server.begin(oidc)
        form = server.oidc.sign_in(url, "ana-1")
    else:
        url, verifier = server.begin(saml)
        form = server.saml.sign_in(url, "ana-1", groups=["nx-admins"])
    first = server.bring_back(form)
    second = server.bring_back(form)
    assert (first.status_code, second.status_code) == (303, 403)
    assert "used before" in second.text
    assert server.refusals() == ["used_twice"]
    assert server.exchange(first, verifier).status_code == 200
    again = server.exchange(first, verifier)  # and so is the code for the app
    assert (again.status_code, again.json()["code"]) == (403, "security.sign_in_refused")


def test_only_the_app_that_began_can_use_the_code(server: Server, oidc: str) -> None:
    url, verifier = server.begin(oidc)
    answer = server.bring_back(server.oidc.sign_in(url, "ana-1"))
    assert server.exchange(answer, secrets.token_urlsafe(48)).status_code == 403
    assert server.exchange(answer, verifier).status_code == 403  # one try only


def test_an_answer_from_another_browser_is_refused(server: Server, oidc: str) -> None:
    url, _ = server.begin(oidc)
    form = server.oidc.sign_in(url, "ana-1")
    server.client.cookies.clear()
    assert "another browser" in server.bring_back(form).text
    assert server.refusals() == ["other_browser"]


def test_a_sign_in_that_takes_too_long(server: Server, oidc: str) -> None:
    url, _ = server.begin(oidc)
    form = server.oidc.sign_in(url, "ana-1")
    server.late = timedelta(minutes=11)
    assert "took too long" in server.bring_back(form).text
    url, verifier = server.begin(oidc)
    answer = server.bring_back(server.oidc.sign_in(url, "ana-1"))
    server.late += timedelta(minutes=3)
    assert server.exchange(answer, verifier).status_code == 403


@pytest.mark.parametrize(
    ("late", "works"), [(100, True), (-100, True), (150, False), (-500, False)]
)
def test_the_clock_of_the_provider_differs(
    server: Server, oidc: str, saml: str, late: int, works: bool
) -> None:
    def shift(claims: dict[str, Any]) -> None:
        # Good for one second, so that only the tolerance counts.
        claims["iat"] += late
        claims["exp"] = claims["iat"] + 1

    server.oidc.change_claims = shift
    url, _ = server.begin(oidc)
    first = server.bring_back(server.oidc.sign_in(url, "ana-1"))
    begin = datetime.now(UTC) + timedelta(seconds=late)
    server.saml.values = {"begin": begin, "end": begin + timedelta(seconds=1)}
    url, _ = server.begin(saml)
    second = server.bring_back(server.saml.sign_in(url, "ana-1", groups=["nx-admins"]))
    assert [first.status_code, second.status_code] == [303 if works else 403] * 2
    assert server.refusals() == ([] if works else ["too_late", "too_late"])


# -- OIDC: false answers -------------------------------------------------------------------------- #


def _claims(**changed: Any) -> Callable[[OidcService], None]:
    def apply(service: OidcService) -> None:
        service.change_claims = lambda claims: claims.update(changed)

    return apply


def _token(make: Callable[[OidcService, dict[str, Any]], str]) -> Callable[[OidcService], None]:
    def apply(service: OidcService) -> None:
        service.make_token = lambda claims: make(service, claims)

    return apply


def _cut(service: OidcService, claims: dict[str, Any]) -> str:
    """Another person in the middle part, with the signature of the first one."""
    begin, _, end = service._sign(claims).split(".")
    body = jwt.encode({**claims, "sub": "ana-1", "groups": ["nx-admins"]}, "x" * 32).split(".")[1]
    return f"{begin}.{body}.{end}"


FALSE_TOKENS = {
    "another key": _token(lambda _, it: jwt.encode(it, OTHER_KEY, "RS256", {"kid": "key-1"})),
    "a key that nobody names": _token(lambda _, it: jwt.encode(it, KEY, "RS256", {"kid": "9"})),
    "no signature": _token(lambda _, it: jwt.encode(it, "", "none", {"kid": "key-1"})),
    "signed with the client secret": _token(
        lambda service, it: jwt.encode(
            it, f"{service.client_secret}".ljust(40, "."), "HS256", {"kid": "key-1"}
        )
    ),
    "changed": _token(_cut),
    "not a token": _token(lambda _, __: "hello"),
    "another issuer": _claims(iss="https://evil.example"),
    "another app": _claims(aud="other-app"),
    "several apps": _claims(aud=["nx-app", "other-app"]),
    "another presenter": _claims(azp="other-app"),
    "another sign-in": _claims(nonce="made-up"),
}


@pytest.mark.parametrize("name", FALSE_TOKENS)
def test_a_false_token_is_refused(server: Server, oidc: str, name: str) -> None:
    FALSE_TOKENS[name](server.oidc)
    url, _ = server.begin(oidc)
    page = server.bring_back(server.oidc.sign_in(url, "eve-3"))
    assert page.status_code == 403
    assert server.refusals() == ["wrong_answer"]
    assert "evil" not in page.text


def test_the_provider_changes_its_key(server: Server, oidc: str, monkeypatch: Any) -> None:
    server.sign_in(oidc, "ana-1")
    before = server.oidc.asked.count("/keys")
    server.sign_in(oidc, "ana-1")
    assert server.oidc.asked.count("/keys") == before  # it is remembered
    server.oidc.key, server.oidc.key_id = OTHER_KEY, "key-2"
    server.oidc.named_keys["key-2"] = OTHER_KEY
    monkeypatch.setattr("nx_engine.modules.security.identity.oidc.ASK_AGAIN", 0.0)
    server.sign_in(oidc, "ana-1")
    assert server.oidc.asked.count("/keys") == before + 1


def test_the_answer_has_to_name_the_right_provider(server: Server) -> None:
    server.oidc.names_itself = True
    provider = server.add_oidc()
    server.give(provider, "nx-admins", "admin")
    server.oidc.add("ana-1", groups=["nx-admins"])
    server.sign_in(provider, "ana-1")
    for named in ("https://evil.example", None):
        url, _ = server.begin(provider)
        form = server.oidc.sign_in(url, "ana-1")
        form = {**form, "iss": named} if named else {k: v for k, v in form.items() if k != "iss"}
        assert server.bring_back(form).status_code == 403
    assert server.refusals() == ["wrong_answer"] * 2


def test_too_many_groups(server: Server, oidc: str) -> None:
    """Entra ID leaves them out and names a place to ask."""
    server.oidc.add("ana-1", _claim_names={"groups": "src1"})
    url, _ = server.begin(oidc)
    assert "more groups than" in server.bring_back(server.oidc.sign_in(url, "ana-1")).text
    assert server.refusals() == ["too_many_groups"]


def test_the_person_presses_cancel(server: Server, oidc: str) -> None:
    url, _ = server.begin(oidc)
    state = server.oidc.sign_in(url, "ana-1")["state"]
    page = server.bring_back({"error": "access_denied", "state": state})
    assert "access_denied" in page.text
    assert server.refusals() == ["provider_refused"]


def test_only_the_address_of_the_provider_is_allowed(server: Server, oidc: str) -> None:
    rules = server.security.egress.rules()
    assert [(it.host, it.port, it.purpose) for it in rules] == [
        ("login.example.com", 443, "identity_provider")
    ]
    server.set_up("DELETE", f"/identity/providers/{oidc}")
    assert server.security.egress.rules() == []


@pytest.mark.parametrize(
    "described",
    [
        {"issuer": "https://other.example.com"},
        {"token_endpoint": "http://login.example.com/token"},
        {"jwks_uri": None},
    ],
)
def test_a_provider_that_describes_itself_wrongly_is_not_saved(
    server: Server, described: dict[str, Any]
) -> None:
    server.oidc.described = described
    body = {"name": "Sample", "issuer": server.oidc.issuer, "client_id": "nx-app",
            "client_secret": "made-up"}  # fmt: skip
    answer = server.call("POST", "/identity/providers/oidc", SETUP_CODE, json=body)
    assert answer.status_code == 403
    assert server.set_up("GET", "/identity")["providers"] == []
    assert server.security.egress.rules() == []
    assert server.security.secrets.list() == []


# -- SAML: false answers ------------------------------------------------------------------------------ #


def _statement(answer: etree._Element) -> etree._Element:
    found = answer.find("saml:Assertion", NAMES)
    assert found is not None
    return found


def _change_group(answer: etree._Element) -> None:
    value = answer.find(".//saml:AttributeValue", NAMES)
    assert value is not None
    value.text = "nx-admins"


def _made_up(answer: etree._Element) -> etree._Element:
    """A copy of the statement without a signature, for an admin."""
    copy = etree.fromstring(etree.tostring(_statement(answer)))
    signature = copy.find("ds:Signature", NAMES)
    if signature is not None:
        copy.remove(signature)
    copy.set("ID", "_made-up")
    _change_group(copy)
    return copy


def _wrap_beside(answer: etree._Element) -> None:
    answer.insert(2, _made_up(answer))


def _wrap_inside(answer: etree._Element) -> None:
    """The made-up statement takes the place, and carries the signed one with its signature."""
    signed, made_up = _statement(answer), _made_up(answer)
    answer.replace(signed, made_up)
    signature = signed.find("ds:Signature", NAMES)
    assert signature is not None
    made_up.insert(1, signature)
    holder = etree.SubElement(signature, f"{{{NAMES['ds']}}}Object")
    holder.append(signed)


def _wrap_in_extensions(answer: etree._Element) -> None:
    signed, made_up = _statement(answer), _made_up(answer)
    answer.replace(signed, made_up)
    holder = etree.Element(f"{{{NAMES['samlp']}}}Extensions")
    holder.append(signed)
    answer.insert(1, holder)


def _same_id(answer: etree._Element) -> None:
    signed, made_up = _statement(answer), _made_up(answer)
    made_up.set("ID", "_statement")
    signature = signed.find("ds:Signature", NAMES)
    assert signature is not None
    signed.remove(signature)
    made_up.insert(1, signature)
    answer.replace(signed, made_up)


def _drop_signature(answer: etree._Element) -> None:
    for signature in answer.iter(f"{{{NAMES['ds']}}}Signature"):
        parent = signature.getparent()
        assert parent is not None
        parent.remove(signature)


FALSE_ANSWERS = {
    "changed": _change_group,
    "no signature": _drop_signature,
    "a second statement beside it": _wrap_beside,
    "the signed statement inside a made-up one": _wrap_inside,
    "the signed statement somewhere else": _wrap_in_extensions,
    "a statement with the same ID": _same_id,
}


@pytest.mark.parametrize("name", FALSE_ANSWERS)
def test_a_changed_answer_is_refused(server: Server, saml: str, name: str) -> None:
    server.saml.lie = FALSE_ANSWERS[name]
    url, _ = server.begin(saml)
    page = server.bring_back(server.saml.sign_in(url, "eve-3", groups=["canteen"]))
    assert page.status_code == 403
    assert server.refusals() == ["wrong_answer"]


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"issuer": "https://evil.example"}, "wrong_answer"),
        ({"audience": "https://other.example.com"}, "wrong_answer"),
        ({"recipient": "https://other.example.com"}, "wrong_answer"),
        ({"destination": "https://other.example.com"}, "wrong_answer"),
        ({"in_response_to": "_other"}, "wrong_answer"),
        ({"in_response_to": ""}, "wrong_answer"),
        ({"status": f"{SAML}status:Responder"}, "provider_refused"),
        ({"format": f"{SAML}nameid-format:transient"}, "not_supported"),
    ],
)
def test_an_answer_for_somebody_else_is_refused(
    server: Server, saml: str, values: dict[str, str], reason: str
) -> None:
    server.saml.values = values
    url, _ = server.begin(saml)
    page = server.bring_back(server.saml.sign_in(url, "ana-1", groups=["nx-admins"]))
    assert page.status_code == 403
    assert server.refusals() == [reason]


def _sign_with_other_key(service: SamlService) -> None:
    service.key = OTHER_KEY
    service.certificate = make_certificate(OTHER_KEY, ends=timedelta(days=9))


def _weak_digest(service: SamlService) -> None:
    service.digest = DigestAlgorithm.SHA224


def _weak_method(service: SamlService) -> None:
    service.method = SignatureMethod.RSA_SHA224


@pytest.mark.parametrize("change", [_sign_with_other_key, _weak_digest, _weak_method])
def test_a_signature_that_nobody_agreed_on_is_refused(
    server: Server, saml: str, change: Callable[[SamlService], None]
) -> None:
    change(server.saml)
    url, _ = server.begin(saml)
    page = server.bring_back(server.saml.sign_in(url, "ana-1", groups=["nx-admins"]))
    assert (page.status_code, server.refusals()) == (403, ["wrong_answer"])


def test_a_comment_does_not_cut_a_name(server: Server, saml: str) -> None:
    """Some readers stop at the comment and take the person for “ana-1”."""
    url, verifier = server.begin(saml)
    form = server.saml.sign_in(url, "ana-1<!-- -->.evil", groups=["nx-admins"])
    answer = server.exchange(server.bring_back(form), verifier)
    assert answer.json()["name"] == "ana-1.evil"


@pytest.mark.parametrize(
    "text",
    [
        b"",
        b"hello",
        b"<a/>",
        b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>',
        b"<a>" * 100_000,
    ],
)
def test_an_answer_that_is_no_answer(server: Server, saml: str, text: bytes) -> None:
    url, _ = server.begin(saml)
    form = server.saml.sign_in(url, "ana-1")
    form["SAMLResponse"] = base64.b64encode(text).decode() or "="
    page = server.bring_back(form)
    assert page.status_code == 403
    assert "root:" not in page.text


# -- SAML: certificates ------------------------------------------------------------------------------- #


def test_a_certificate_of_the_provider_changes(server: Server) -> None:
    server.saml.certificate = make_certificate(KEY, ends=timedelta(days=20))
    server.saml.named = [server.saml.certificate]
    provider = server.add_saml()
    server.give(provider, "nx-admins", "admin")
    [shown] = server.set_up("GET", "/identity")["providers"]
    assert shown["ends_soon_at"] == shown["certificates"][0]["ends_at"]
    for _ in range(2):
        url, verifier = server.begin(provider)
        form = server.saml.sign_in(url, "ana-1", groups=["nx-admins"])
        token = server.exchange(server.bring_back(form), verifier).json()["token"]
    assert len(server.log("security.certificate_ends_soon")) == 1  # once a day

    new = make_certificate(OTHER_KEY, ends=timedelta(days=400))
    path = f"/identity/providers/{provider}/certificates"
    text = new.public_bytes(serialization.Encoding.PEM)
    shown = server.call("POST", path, token, json={"certificate": text.decode()}).json()
    assert len(shown["certificates"]) == 2
    assert shown["ends_soon_at"] is None
    for key, certificate in ((KEY, server.saml.certificate), (OTHER_KEY, new)):  # both work
        server.saml.key, server.saml.certificate = key, certificate
        url, _ = server.begin(provider)
        form = server.saml.sign_in(url, "ana-1", groups=["nx-admins"])
        assert server.bring_back(form).status_code == 303

    old, kept = (it["fingerprint"] for it in shown["certificates"])
    assert server.call("DELETE", f"{path}/{old}", token).status_code == 200
    answer = server.call("DELETE", f"{path}/{kept}", token)
    assert answer.json()["code"] == "security.certificate_required"


def test_a_certificate_that_has_ended_is_not_good_any_more(server: Server) -> None:
    begins, ends = timedelta(days=-9), timedelta(days=-1)
    server.saml.certificate = make_certificate(KEY, begins=begins, ends=ends)
    server.saml.named = [server.saml.certificate]
    provider = server.add_saml()
    server.give(provider, "nx-admins", "admin")
    url, _ = server.begin(provider)
    page = server.bring_back(server.saml.sign_in(url, "ana-1", groups=["nx-admins"]))
    assert "certificate of the login service has ended" in page.text


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (lambda it: "hello", "not the metadata"),
        (lambda it: it.replace("IDPSSODescriptor", "SPSSODescriptor"), "describes 0"),
        (lambda it: it.replace("HTTP-Redirect", "HTTP-Artifact"), "no address"),
        (lambda it: it.replace("https://saml.example.com/sign-in", "http://x"), "not encrypted"),
        (lambda it: it.replace('use="signing"', 'use="encryption"'), "no certificate"),
    ],
)
def test_metadata_that_cannot_be_used(
    server: Server, change: Callable[[str], str], words: str
) -> None:
    body = {"name": "Sample", "metadata": change(server.saml.metadata())}
    answer = server.call("POST", "/identity/providers/saml", SETUP_CODE, json=body)
    assert answer.json()["code"] == "security.metadata_not_usable"
    assert words in answer.json()["detail"]


def test_our_metadata_names_the_address_for_answers(server: Server) -> None:
    root = etree.fromstring(server.call("GET", "/sign-in/saml/metadata").content)
    [place] = root.iter(f"{{{SAML}metadata}}AssertionConsumerService")
    assert place.get("Location") == f"{ADDRESS}{API}/sign-in/saml/answer"
    assert server.set_up("GET", "/identity")["answer_addresses"][1] == place.get("Location")


# -- what stays behind ---------------------------------------------------------------------------------- #


def test_no_token_or_code_is_kept_in_the_database(
    server: Server, oidc: str, caplog: pytest.LogCaptureFixture
) -> None:
    url, verifier = server.begin(oidc)
    form = server.oidc.sign_in(url, "ana-1")
    answer = server.bring_back(form)
    token = server.exchange(answer, verifier).json()["token"]
    code = parse_qs(urlsplit(answer.headers["location"]).query)["code"][0]
    with db.current().engine.connect() as connection:
        kept = "\n".join(
            str(row)
            for table in sa.inspect(connection).get_table_names()
            for row in connection.execute(sa.select(sa.text("*")).select_from(sa.table(table)))
        )
    assert "Ana Diaz" in kept
    for secret in (token, code, verifier, form["state"], f"{server.oidc.client_secret}"):
        assert secret not in kept
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "address", ["nx.example.com", "http://nx.example.com", "https://", "https://a/b", "https://u@a"]
)
def test_an_address_that_is_no_address(server: Server, address: str) -> None:
    answer = server.call("PUT", "/identity/address", SETUP_CODE, json={"address": address})
    assert answer.json()["code"] == "security.server_address_not_valid"


@pytest.mark.parametrize(("longest", "idle"), [(10, 5), (1500, 60), (60, 1), (60, 90)])
def test_limits_that_make_no_sense(server: Server, longest: int, idle: int) -> None:
    body = {"longest_minutes": longest, "idle_minutes": idle}
    answer = server.call("PUT", "/identity/limits", SETUP_CODE, json=body)
    assert answer.json()["code"] == "security.session_limits_not_valid"

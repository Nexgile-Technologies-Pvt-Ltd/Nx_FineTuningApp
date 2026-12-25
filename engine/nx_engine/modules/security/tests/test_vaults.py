"""Passwords that stay in the vault of the customer (#192, SRC-3). Every vault here is made up."""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import (
    AuditFilter,
    EgressPurpose,
    SecretNeedsEntryError,
    SecretNotInVaultError,
    SecretStoreLockedError,
    VaultReferenceError,
    VaultRefusedError,
    VaultUnavailableError,
)
from nx_engine.core import db, registry
from nx_engine.fakes.security import FakeSecrets
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.roles import Role
from nx_engine.modules.security.service import SecurityService, for_workspace
from nx_engine.modules.security.tests.internet import Internet
from nx_engine.modules.security.tests.team_server import CLAIMS, PAYMENTS, as_server, running
from nx_engine.modules.security.tests.vaults import (
    ACCESS_KEY,
    APPLICATION,
    CLOUD,
    FROM_THE_CLUSTER,
    KINDS,
    LOGIN,
    ROLE_ID,
    TENANT,
    Aws,
    Hashicorp,
    RealVault,
    StandIn,
    real_vault,
)
from nx_engine.modules.security.vault import clients, service
from nx_engine.modules.security.vault.references import read_reference

API = "/api/v1/security/vaults"
VALUE = "made-up-password-9b2d"
NAME = "sources/crm/password"
REFERENCE = "vault:claims/claims/crm#password"


@pytest.fixture(autouse=True)
def _store_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_TEST_SECRET_STORE", "memory")


@pytest.fixture(scope="module")
def _internet(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Internet]:
    internet = Internet(tmp_path_factory.mktemp("internet"))
    yield internet
    internet.close()


class Office:
    """The app, a vault of the customer, and a clock that can go forward."""

    def __init__(self, client: TestClient, internet: Internet, security: SecurityService) -> None:
        self.client = client
        self.internet = internet
        self.security = security
        self.late = 0.0
        self.vault: StandIn = Hashicorp()
        security.vaults._clock = lambda: time.monotonic() + self.late
        self.play(self.vault)

    def play(self, vault: StandIn) -> None:
        self.vault = vault
        vault.secrets = {
            "claims/crm": {"user": "nx", "password": VALUE}, "claims/one": {"key": VALUE},
            "claims-crm": {"user": "nx", "password": VALUE}, "claims-text": VALUE,
            "hr/pay": {"password": "made-up-password-of-hr"},
        }  # fmt: skip
        self.internet.respond = vault.respond

    def add(self, status: int = 201, *, kind: str = "hashicorp", **more: Any) -> Any:
        body = {"name": "claims", "kind": kind, "credential": self.vault.login} | {
            name: more.pop(name) for name in ("name", "credential", "project_id") if name in more
        }
        login = LOGINS[kind] | more
        answer = self.client.post(API, json={**body, "login": login})
        assert answer.status_code == status, answer.text
        return answer.json()

    def put(self, value: str = REFERENCE, name: str = NAME) -> Any:
        return self.security.secrets.put(name, value, label="Password of the CRM")

    def get(self, name: str = NAME) -> str:
        return self.security.secrets.get(name).reveal()

    def vaults(self) -> Any:
        return self.client.get(API).json()

    def log(self, action: str) -> list[Any]:
        return list(self.security.audit.search(AuditFilter(action=f"security.{action}")).entries)

    def places(self) -> set[str]:
        rules = self.security.egress.rules()
        return {it.host for it in rules if it.purpose is EgressPurpose.VAULT}


LOGINS: dict[str, dict[str, Any]] = {
    "hashicorp": {
        "way": "credential", "address": "https://vault.example.com:8200", "client_id": ROLE_ID,
        "begins_with": "claims", "test_path": "claims/one",
    },
    "azure": {
        "way": "credential", "address": "https://claims.vault.azure.net", "tenant": TENANT,
        "client_id": APPLICATION, "begins_with": "claims", "test_path": "claims-text",
    },
    "aws": {
        "way": "credential", "region": "eu-central-1", "client_id": ACCESS_KEY,
        "begins_with": "claims", "test_path": "claims/crm#user",
    },
    "google": {
        "way": "credential", "google_project": "claims-prod", "begins_with": "claims",
        "test_path": "claims-text",
    },
}  # fmt: skip


@pytest.fixture
def office(client: TestClient, _internet: Internet, monkeypatch: pytest.MonkeyPatch) -> Office:
    security = for_workspace()
    _internet.play(monkeypatch)
    monkeypatch.setattr(security.egress, "_look_up", _internet.look_up)
    security.egress.set_certificate_file(str(_internet.certificate_file))
    return Office(client, _internet, security)


def everything_saved(security: SecurityService) -> str:
    """Every row of every table, and every value in the store of the operating system."""
    with db.read_session() as session:
        tables = sa.inspect(session.get_bind()).get_table_names()
        rows = [
            str(row)
            for name in tables
            for row in session.execute(sa.text(f'SELECT * FROM "{name}"'))
        ]
    return "\n".join(rows) + str(vars(security.secrets._store))


# -- the acceptance criterion ---------------------------------------------------------------------- #


def test_the_app_stores_only_the_reference(office: Office) -> None:
    office.add()
    info = office.put()
    assert (info.state, info.reference) == ("in_vault", REFERENCE)
    assert office.get() == VALUE
    saved = everything_saved(office.security)
    assert VALUE not in saved
    assert base64.b64encode(VALUE.encode()).decode() not in saved
    assert REFERENCE in saved
    shown = office.client.get("/api/v1/security/secrets").text
    assert REFERENCE in shown and VALUE not in shown
    assert office.security.secrets.mask(f"error with {VALUE}") == "error with •••"


def test_a_reference_takes_the_place_of_a_password_and_back(office: Office) -> None:
    office.add()
    office.put("an earlier password")
    assert office.get() == "an earlier password"
    office.put()
    store = str(vars(office.security.secrets._store))
    assert base64.b64encode(b"an earlier password").decode() not in store
    assert office.get() == VALUE
    office.put("a later password")
    assert office.get() == "a later password"
    assert office.security.secrets.references() == []


def test_the_login_and_the_values_are_in_no_answer_and_in_no_log(office: Office) -> None:
    vault = office.add()
    office.put()
    office.get()
    answers = office.client.get(API).text + office.client.post(f"{API}/{vault['id']}/test").text
    with db.read_session() as session:
        log = "".join(
            str(it) for it in session.execute(sa.text("SELECT * FROM security_audit_entries"))
        )
    for text in (answers, log):
        assert LOGIN not in text and VALUE not in text
    assert vault["example"] == "vault:claims/claims/one"


# -- a password changes, or the vault is down ------------------------------------------------------- #


def test_a_password_that_changes_in_the_vault(office: Office) -> None:
    office.add()
    office.put()
    office.vault.secrets["claims/crm"]["password"] = "the next one"
    office.late += service.FRESH
    assert office.get() == "the next one"


def test_many_requests_ask_the_vault_once(office: Office) -> None:
    office.add()
    office.put()
    before = office.vault.reads
    found = list[str]()
    office.late += service.FRESH
    threads = [threading.Thread(target=lambda: found.append(office.get())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert found == [VALUE] * 8
    assert office.vault.reads == before + 1
    assert office.vault.logins == 2, "one to test it, and one that stays"


def test_the_vault_is_down(office: Office) -> None:
    """Work that has begun goes on for an hour. Nothing else gets a value."""
    vault = office.add()
    office.put()
    office.security.secrets.put("sources/other/key", "vault:claims/claims/one")
    office.late += service.GOES_ON - 100
    office.get()  # read again a moment before the break
    office.vault.is_down = True
    office.late += service.GOES_ON - 100
    assert office.get() == VALUE
    with pytest.raises(VaultUnavailableError) as failed:
        office.get("sources/other/key")  # read too long ago
    assert isinstance(failed.value, SecretStoreLockedError), "the other modules wait"
    assert "claims" in failed.value.detail and "503" in failed.value.detail
    office.late += 101
    with pytest.raises(VaultUnavailableError):
        office.get()
    shown = office.vaults()[0]
    assert shown["failing_since"] and shown["problem"] == failed.value.detail
    assert len(office.log("vault_failed")) == 1, "one entry and one alert for the whole break"
    assert len(office.security.alerts.about(vault["id"])) == 1

    office.vault.is_down = False
    office.late += service.PAUSE
    assert office.get() == VALUE
    assert office.vaults()[0]["failing_since"] is None
    assert len(office.log("vault_works_again")) == 1


def test_a_vault_that_is_down_gets_no_flood_of_questions(office: Office) -> None:
    office.add()
    office.put()
    office.vault.is_down = True
    office.late += service.FRESH
    before = len(office.vault.asked)
    for _ in range(20):
        assert office.get() == VALUE
    assert len(office.vault.asked) == before + 1
    office.late += service.PAUSE
    office.get()
    assert len(office.vault.asked) == before + 2


def test_a_slow_vault_does_not_hold_up_other_passwords(office: Office) -> None:
    office.add()
    office.put()
    office.put("an ordinary password", "sources/files/password")
    answers = office.internet.respond
    goes_on = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        goes_on.wait(5)
        return answers(request)

    office.internet.respond = slow
    office.late += service.FRESH
    waiting = threading.Thread(target=office.get)
    waiting.start()
    try:
        started = time.monotonic()
        assert office.get("sources/files/password") == "an ordinary password"
        assert time.monotonic() - started < 2
    finally:
        goes_on.set()
        waiting.join()


# -- the vault says no ------------------------------------------------------------------------------ #


def test_the_secret_is_gone(office: Office) -> None:
    """The vault answers, so the app does not go on with the earlier value."""
    office.add()
    office.put()
    del office.vault.secrets["claims/crm"]
    office.late += service.FRESH
    with pytest.raises(SecretNotInVaultError) as refused:
        office.get()
    assert isinstance(refused.value, SecretNeedsEntryError)
    office.vault.is_down = True
    with pytest.raises(VaultUnavailableError):
        office.get()
    assert office.log("vault_failed"), "now it is the vault, and not only this secret"


def test_the_vault_takes_the_right_away(office: Office) -> None:
    office.add()
    office.put()
    office.vault.forbidden.add("claims/crm")
    office.late += service.FRESH
    with pytest.raises(VaultRefusedError, match="does not let this app read “claims/crm”"):
        office.get()
    assert office.vaults()[0]["failing_since"] is None, "the others still work"


def test_the_login_ends_early(office: Office) -> None:
    office.add()
    office.put()
    office.vault.tokens.clear()
    office.late += service.FRESH
    assert office.get() == VALUE
    office.vault.tokens.clear()
    office.vault.login = "somebody has changed it"
    office.late += service.FRESH
    with pytest.raises(VaultRefusedError, match="does not accept the login"):
        office.get()
    assert office.vaults()[0]["failing_since"]
    assert "“Passwords and keys”" in office.vaults()[0]["next_step"]


def test_a_login_is_renewed_before_its_end(office: Office) -> None:
    office.vault.lease = 100  # type: ignore[attr-defined]
    office.add()
    office.put()
    assert office.vault.logins == 2
    office.late += 79
    office.get()
    assert office.vault.logins == 2
    office.late += service.FRESH
    office.get()
    assert office.vault.logins == 3


@pytest.mark.parametrize(
    ("reference", "says"),
    [
        ("vault:claims/claims/crm", "has these fields: “user”, “password”"),
        ("vault:claims/claims/crm#pin", "has no field “pin”"),
        ("vault:claims/claims/nothing", "has no secret “claims/nothing”"),
        ("vault:claims/hr/pay#password", "only read what begins with “claims/”"),
        ("vault:claims/claims-hr/pay#password", "only read what begins with “claims/”"),
        ("vault:claims/claims/../hr/pay#password", "cannot have"),
        ("vault:claims/claims//crm#password", "cannot have"),
        ("vault:claims/claims/%2e%2e/hr/pay#password", "not allowed"),
        ("vault:other/claims/crm#password", "no vault with the name “other”"),
        ("vault:", "not a complete reference"),
        ("vault:claims", "not a complete reference"),
        ("vault:Claims/claims/crm", "not a complete reference"),
    ],
)
def test_a_reference_that_leads_nowhere_is_refused_at_once(
    office: Office, reference: str, says: str
) -> None:
    office.add()
    with pytest.raises((VaultReferenceError, SecretNotInVaultError), match=says):
        office.put(reference)
    assert office.security.secrets.references() == []


def test_a_reference_reads_back_as_it_was_written() -> None:
    for text in (REFERENCE, "vault:a/b", "vault:a-1/with space/x#a field#b"):
        assert str(read_reference(f"  {text} ")) == text


def test_the_fake_does_the_same() -> None:
    secrets = FakeSecrets()
    with pytest.raises(SecretNotInVaultError):
        secrets.put(NAME, REFERENCE)
    secrets.vault[REFERENCE] = VALUE
    info = secrets.put(NAME, REFERENCE)
    assert (info.state, info.reference) == ("in_vault", REFERENCE)
    secrets.vault[REFERENCE] = "the next one"
    assert secrets.get(NAME).reveal() == "the next one"
    secrets.put(NAME, "a password")
    assert secrets.get(NAME).reveal() == "a password"


# -- who may use which vault ------------------------------------------------------------------------- #


def test_a_project_cannot_use_the_vault_of_another(
    settings: Any, _internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    with running(as_server(settings, monkeypatch), monkeypatch) as server:
        security = for_workspace()
        _internet.play(monkeypatch)
        monkeypatch.setattr(security.egress, "_look_up", _internet.look_up)
        security.egress.set_certificate_file(str(_internet.certificate_file))
        office = Office(server.client, _internet, security)
        server.everywhere("ana", Role.ADMIN)
        server.add("ben", (Role.BUILDER, CLAIMS))
        server.add("eva", (Role.BUILDER, PAYMENTS), (Role.VIEWER, CLAIMS))
        body = {
            "name": "claims",
            "kind": "hashicorp",
            "credential": LOGIN,
            "login": LOGINS["hashicorp"],
        }
        assert server.ask("ben", "POST", API, json=body).status_code == 403
        real = registry.get
        monkeypatch.setattr(registry, "get", lambda it: _Projects() if it is Projects else real(it))
        assert server.ask("ana", "POST", API, json=body | {"project_id": CLAIMS}).status_code == 201
        for person, may in (("ben", True), ("eva", False), ("ana", True)):
            with who.acting(server._find(person)):
                if may:
                    office.put()
                    continue
                with pytest.raises(VaultReferenceError, match="You have no vault with the name"):
                    office.put()
        assert office.get() == VALUE, "a job that runs by itself reads it"


class _Projects:
    def get(self, project_id: str) -> None:
        assert project_id == CLAIMS


# -- add, change and remove --------------------------------------------------------------------------- #


def test_a_vault_that_does_not_work_is_not_added(office: Office) -> None:
    refused = office.add(403, credential="wrong")
    assert refused["code"] == "security.vault_refused"
    missing = office.add(400, test_path="claims/nothing")
    assert missing["code"] == "security.secret_not_in_vault"
    office.vault.is_down = True
    assert office.add(503)["code"] == "security.vault_unavailable"
    assert office.vaults() == [] and office.places() == set()
    assert office.security.secrets.list() == []
    assert len(office.log("vault_test_failed")) == 3


@pytest.mark.parametrize(
    ("changed", "says"),
    [
        ({"address": "http://vault.example.com"}, "begins with https://"),
        ({"address": "https://vault.example.com/v1/secret"}, "only the address"),
        ({"address": "https://user:made-up@vault.example.com"}, "only the address"),
        ({"address": ""}, "not a valid address|does not know this kind"),
        ({"client_id": ""}, "role ID"),
        ({"way": "computer"}, "role for Kubernetes"),
        ({"mount": "a/../sys"}, "secrets engine"),
        ({"namespace": "a//b"}, "namespace"),
        ({"test_path": "hr/pay"}, "secret for the test"),
        ({"test_path": REFERENCE}, "without the name of the vault"),
        ({"credential": None}, "password for the login is missing"),
        ({"credential": REFERENCE}, "cannot come from a vault"),
    ],
)
def test_settings_that_cannot_be_right(office: Office, changed: dict[str, Any], says: str) -> None:
    answer = office.add(422, **changed)
    assert re.search(says, answer["detail"]), answer
    assert office.vault.asked == []


def test_a_name_is_there_once(office: Office) -> None:
    office.add()
    assert "already" in office.add(422)["detail"]


def test_the_saved_login_goes_only_where_it_went_before(office: Office) -> None:
    vault = office.add()
    place, login = f"{API}/{vault['id']}", vault["login"]
    office.internet.requests.clear()
    moved = office.client.put(
        place, json={"login": login | {"address": "https://other.example.com"}}
    )
    assert moved.status_code == 422 and "Enter the password again" in moved.json()["next_step"]
    assert office.internet.requests == []

    office.put()
    wider = office.client.put(place, json={"login": login | {"begins_with": ""}})
    assert wider.status_code == 200, wider.text
    office.put("vault:claims/hr/pay#password", "sources/hr/password")
    assert office.client.put(place, json={"login": login}).status_code == 200
    with pytest.raises(VaultReferenceError):
        office.get("sources/hr/password")  # what the vault may no longer give ends at once
    assert office.get() == VALUE

    office.vault.login = "the next login"
    moved = office.client.put(
        place,
        json={
            "login": login | {"address": "https://other.example.com"},
            "credential": "the next login",
        },
    )
    assert moved.status_code == 200 and office.places() == {"other.example.com"}
    assert office.get() == VALUE


def test_a_change_that_does_not_work_changes_nothing(office: Office) -> None:
    vault = office.add()
    office.put()
    login = vault["login"] | {"address": "https://other.example.com"}
    refused = office.client.put(
        f"{API}/{vault['id']}", json={"login": login, "credential": "wrong"}
    )
    assert refused.status_code == 403
    assert office.vaults()[0]["login"] == vault["login"]
    assert office.places() == {"vault.example.com"}
    office.late += service.FRESH
    assert office.get() == VALUE


def test_a_vault_that_is_in_use_stays(office: Office) -> None:
    vault = office.add()
    office.put()
    assert office.vaults()[0]["used_by"] == ["Password of the CRM"]
    refused = office.client.delete(f"{API}/{vault['id']}")
    assert refused.status_code == 409 and "Password of the CRM" in refused.json()["detail"]
    office.security.secrets.delete(NAME)
    assert office.client.delete(f"{API}/{vault['id']}").status_code == 204
    assert office.places() == set() and office.security.secrets.list() == []


def test_the_login_of_a_vault_cannot_come_from_the_vault(office: Office) -> None:
    vault = office.add()
    entry = {"name": f"security/{vault['id']}/vault_login", "value": "vault:claims/claims/one"}
    assert office.client.put("/api/v1/security/secrets", json=entry).status_code == 422


def test_an_address_that_an_admin_allowed_stays(office: Office) -> None:
    office.security.egress.allow("vault.example.com", 8200, EgressPurpose.VAULT, note="By hand")
    vault = office.add()
    office.client.delete(f"{API}/{vault['id']}")
    assert office.places() == {"vault.example.com"}


@pytest.mark.parametrize(
    ("form", "hosts"),
    [
        ({"kind": "hashicorp", "way": "token", "address": "https://vault.example.com:8200"},
         ["vault.example.com:8200"]),
        ({"kind": "azure", "way": "credential", "address": "https://claims.vault.azure.net"},
         ["claims.vault.azure.net", "login.microsoftonline.com"]),
        ({"kind": "azure", "way": "computer", "address": "https://claims.vault.azure.net"},
         ["claims.vault.azure.net", "login.microsoftonline.com", CLOUD]),
        ({"kind": "aws", "way": "credential", "region": "eu-central-1"},
         ["secretsmanager.eu-central-1.amazonaws.com"]),
        ({"kind": "aws", "way": "computer", "region": "eu-central-1"},
         ["secretsmanager.eu-central-1.amazonaws.com", "sts.eu-central-1.amazonaws.com"]),
        ({"kind": "google", "way": "credential"},
         ["secretmanager.googleapis.com", "oauth2.googleapis.com"]),
        ({"kind": "google", "way": "computer"}, ["secretmanager.googleapis.com", CLOUD]),
        ({"kind": "aws", "way": "computer", "region": "eu-"}, []),
        ({"kind": "azure", "way": "computer", "address": "https://claims.example.com"}, []),
        ({"kind": "hashicorp", "way": "computer", "address": "vault"}, []),
    ],
)  # fmt: skip
def test_the_form_names_every_address_before_it_is_saved(
    office: Office, form: dict[str, str], hosts: list[str]
) -> None:
    answer = office.client.post(f"{API}/hosts", json=form)
    assert (answer.status_code, answer.json()) == (200, {"hosts": hosts})
    assert office.places() == set(), "nothing is allowed yet"


# -- each kind ------------------------------------------------------------------------------------------ #


@pytest.mark.parametrize("kind", list(KINDS))
def test_each_kind_with_a_password(office: Office, kind: str) -> None:
    office.play(KINDS[kind]())
    office.add(kind=kind)
    path = "claims/crm" if kind in {"hashicorp", "aws"} else "claims-crm"
    office.put(f"vault:claims/{path}#password")
    assert office.get() == VALUE
    office.late += service.FRESH
    office.get()
    assert office.vault.logins <= 2

    office.vault.forbidden.add(path)
    office.late += service.FRESH
    with pytest.raises(VaultRefusedError):
        office.get()
    office.vault.forbidden.clear()
    del office.vault.secrets[path]
    with pytest.raises(SecretNotInVaultError):
        office.get()
    office.vault.is_down = True
    with pytest.raises(VaultUnavailableError):
        office.get()
    if kind != "google":  # there, the login is a key and not a password
        refused = office.add(503 if office.vault.is_down else 403, kind=kind, name="again")
        assert refused["code"] == "security.vault_unavailable"
        office.vault.is_down = False
        refused = office.add(403, kind=kind, name="again", credential="wrong")
        assert refused["code"] == "security.vault_refused"
        assert "does not accept the login" in refused["detail"]


@pytest.mark.parametrize("kind", ["hashicorp", "azure", "azure in a cluster", "aws", "google"])
def test_each_kind_without_any_password(
    office: Office, kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cluster or the cloud says who the app is."""
    file = tmp_path / "token"
    file.write_text(FROM_THE_CLUSTER + "\n", "utf-8")
    more: dict[str, Any] = {"way": "computer", "credential": None}
    if kind == "hashicorp":
        monkeypatch.setattr(clients, "KUBERNETES_TOKEN", file)
        more["role"] = "nx"
    elif kind == "azure in a cluster":
        monkeypatch.setenv("AZURE_FEDERATED_TOKEN_FILE", str(file))
        monkeypatch.setenv("AZURE_TENANT_ID", TENANT)
        monkeypatch.setenv("AZURE_CLIENT_ID", APPLICATION)
        more |= {"tenant": "", "client_id": ""}
    elif kind == "aws":
        monkeypatch.setenv("AWS_WEB_IDENTITY_TOKEN_FILE", str(file))
        monkeypatch.setenv("AWS_ROLE_ARN", "arn:aws:iam::123456789012:role/made-up")
    kind = kind.partition(" ")[0]
    office.play(KINDS[kind]())
    vault = office.add(kind=kind, **more)
    form = {name: vault["login"][name] for name in ("way", "address", "region")}
    named = office.client.post(f"{API}/hosts", json=form | {"kind": kind}).json()["hosts"]
    assert {it.partition(":")[0] for it in named} == office.places()
    office.put(
        f"vault:claims/{'claims/crm' if kind in {'hashicorp', 'aws'} else 'claims-crm'}#password"
    )
    assert office.get() == VALUE
    assert office.security.secrets.references() and vault["login"]["way"] == "computer"
    assert [it.name for it in office.security.secrets.list()] == [NAME], "no login is saved"
    assert (CLOUD in office.places()) == (kind in {"azure", "google"})


def test_a_computer_that_nobody_knows(office: Office) -> None:
    refused = office.add(403, way="computer", role="nx", credential=None)
    assert "Kubernetes" in refused["detail"]
    office.play(Aws())
    refused = office.add(403, kind="aws", way="computer", credential=None)
    assert "AWS does not tell" in refused["detail"]


def test_the_cloud_is_not_asked_through_a_proxy(office: Office) -> None:
    """The proxy would get the identity, or give its own."""
    office.security.egress.set_proxy("http://proxy.example.com:3128")
    route = office.security.egress._proxy_for
    from nx_engine.modules.security.egress.addresses import read_url

    assert route(read_url("https://claims.vault.azure.net")) is not None
    assert route(read_url(f"http://{CLOUD}/metadata")) is None


def test_the_older_version_of_the_engine(office: Office) -> None:
    office.add(mount="old", version=1)
    office.put()
    assert office.get() == VALUE


def test_a_token_moves_its_end_by_itself(office: Office) -> None:
    vault = office.vault
    assert isinstance(vault, Hashicorp)
    office.add(way="token", client_id="")
    office.put()
    assert vault.renewed == 0
    vault.token_facts |= {"ttl": 1200}
    office.late += 1000
    office.get()
    assert vault.renewed == 1
    vault.token_facts |= {"policies": ["root"]}
    refused = office.add(403, name="root", way="token", client_id="")
    assert "opens the whole vault" in refused["detail"]


def test_a_vault_that_sends_the_app_on(office: Office) -> None:
    """The login does not follow to an address that nobody has allowed."""
    office.internet.respond = lambda _: httpx.Response(
        307, headers={"location": "https://evil.example/"}
    )
    refused = office.add(503)
    assert "another address" in refused["detail"]
    assert {host for _, host in office.internet.requests[-1:]} == {"vault.example.com:8200"}


def test_a_secret_that_is_no_text(office: Office) -> None:
    office.play(Aws())
    office.vault.secrets["claims/binary"] = b"\xff\xfe"
    office.vault.secrets["claims/text"] = b"made-up text"
    office.vault.secrets["claims/empty"] = ""
    office.add(kind="aws")
    for name in ("binary", "empty"):
        with pytest.raises(SecretNotInVaultError):
            office.put(f"vault:claims/claims/{name}")
    with pytest.raises(SecretNotInVaultError, match="has no fields"):
        office.put("vault:claims/claims/text#password")
    office.put("vault:claims/claims/text")
    assert office.get() == "made-up text"


# -- a real one ------------------------------------------------------------------------------------------ #


@pytest.fixture
def openbao(tmp_path: Path) -> Iterator[RealVault]:
    with real_vault(tmp_path) as ask:
        yield ask


def test_with_a_real_vault(client: TestClient, openbao: RealVault) -> None:
    openbao("POST", "sys/auth/approle", {"type": "approle"})
    policy = 'path "secret/data/claims/*" { capabilities = ["read"] }'
    openbao("PUT", "sys/policies/acl/claims", {"policy": policy})
    openbao("POST", "auth/approle/role/nx", {"token_policies": "claims", "token_ttl": "1h"})
    role = openbao("GET", "auth/approle/role/nx/role-id")["data"]["role_id"]
    login = openbao("POST", "auth/approle/role/nx/secret-id", {})["data"]["secret_id"]
    openbao("POST", "secret/data/claims/crm", {"data": {"user": "nx", "password": VALUE}})
    openbao("POST", "secret/data/hr/pay", {"data": {"password": "made-up"}})
    security = for_workspace()
    late = [0.0]
    security.vaults._clock = lambda: time.monotonic() + late[0]
    settings = {
        "way": "credential", "address": openbao.address, "client_id": role,
        "test_path": "claims/crm#user",
    }  # fmt: skip
    body = {"name": "claims", "kind": "hashicorp", "login": settings, "credential": "wrong"}
    assert client.post(API, json=body).json()["code"] == "security.vault_refused"
    added = client.post(API, json=body | {"credential": login})
    assert added.status_code == 201, added.text
    secrets = security.secrets
    secrets.put(NAME, REFERENCE)
    assert secrets.get(NAME).reveal() == VALUE
    openbao("POST", "secret/data/claims/crm", {"data": {"password": "the next one"}})
    late[0] += service.FRESH
    assert secrets.get(NAME).reveal() == "the next one"
    with pytest.raises(VaultRefusedError):
        secrets.put("sources/hr/password", "vault:claims/hr/pay#password")
    openbao("DELETE", "secret/data/claims/crm")
    late[0] += service.FRESH
    with pytest.raises(SecretNotInVaultError):
        secrets.get(NAME)

    openbao("POST", "secret/data/claims/crm", {"data": {"password": VALUE, "user": "nx"}})
    token = openbao("POST", "auth/token/create", {"policies": ["claims"], "ttl": "1h"})
    with_token = {
        "name": "token", "kind": "hashicorp", "credential": token["auth"]["client_token"],
        "login": settings | {"way": "token"},
    }  # fmt: skip
    added = client.post(API, json=with_token)
    assert added.status_code == 201, added.text
    root = client.post(API, json=with_token | {"name": "root", "credential": "made-up-root"})
    assert root.status_code == 403 and "root token" in root.json()["detail"]
    assert json.dumps(client.get(API).json()).count(login) == 0

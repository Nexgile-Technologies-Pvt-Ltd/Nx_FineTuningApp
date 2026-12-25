"""What only Azure Blob Storage does, against a made-up one. Nothing here ran against a real
account."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest

from nx_engine.modules.sources.connect import (
    ACCOUNT_KEY,
    CLIENT_SECRET,
    SIGN_IN,
    SIGNATURE,
    Address,
    InvalidInputError,
    SettingsError,
    addresses,
    check_settings,
    microsoft_app,
    secret_name,
)
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.signin import SignInState
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.standin_azure import (
    ACCOUNT,
    CONTAINER,
    HOST,
    KEY,
    StandInAzure,
    error,
)
from nx_engine.modules.sources.tests.standin_sharepoint import CLIENT, LOGIN, SECRET, TENANT
from nx_engine.modules.sources.tests.test_signin import in_the_browser, until_over

SETTINGS: dict[str, Any] = {"account": ACCOUNT, "container": CONTAINER}
APP: dict[str, Any] = {"sign_in": "app", "tenant": TENANT, "client_id": CLIENT}
#: The parts of a real signature, with made-up values. A key can hold signs such as + and /.
PARTS = {"sv": "2024-11-04", "se": "2026-12-31T00:00:00Z", "sr": "c", "sig": "made+up/key="}


@dataclass
class Azure(Company):
    remote: StandInAzure = field(default_factory=StandInAzure)

    def connect(self, secrets: dict[str, str], **settings: Any) -> SourceRow:
        return self.connect_to(self.remote.answer, "azure_blob", {**SETTINGS, **settings}, secrets)

    def with_signature(self, rights: str) -> SourceRow:
        self.remote.signature = {**PARTS, "sp": rights}
        text = f"?{urlencode(self.remote.signature)}"
        return self.connect({SIGNATURE: text}, sign_in="signature")

    def problem(self, source: SourceRow) -> ConnectionProblemError:
        with pytest.raises(ConnectionProblemError) as found:
            self.world.service.check_source(source.id)
        return found.value


@pytest.fixture
def azure(monkeypatch: pytest.MonkeyPatch) -> Iterator[Azure]:
    azure = Azure()
    note_waits(azure, monkeypatch)
    azure.remote.put("contracts/a.txt", b"made up")
    yield azure
    azure.world.service.connections.close()


# Who


def test_a_signature_with_two_rights_is_enough(
    azure: Azure, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    source = azure.with_signature("rl")
    assert azure.sync(source).counts["added"] == 1
    assert set(azure.remote.actions) == {"l", "r"}
    assert "sig=" not in caplog.text and "made+up" not in caplog.text
    # A signature for one container cannot list all containers.
    (place,) = azure.world.service.list_places(source.id)
    assert place.name == CONTAINER


@pytest.mark.parametrize(("rights", "missing"), [("l", "Read (r)"), ("r", "List (l)")])
def test_a_missing_right_of_a_signature_is_named(azure: Azure, rights: str, missing: str) -> None:
    problem = azure.problem(azure.with_signature(rights))
    assert f"a shared access signature with the permission “{missing}”" in problem.next_step


def test_a_signature_that_is_over_is_explained(azure: Azure) -> None:
    source = azure.with_signature("rl")
    detail = "Signature not valid in the specified time frame: Start [made up] - Expiry [made up]"
    azure.remote.troubles.append(error(403, "AuthenticationFailed", "made up", detail))
    assert "not valid any more, or not yet" in azure.problem(source).detail


def test_an_app_registration_signs_in_by_itself(azure: Azure) -> None:
    source = azure.connect({CLIENT_SECRET: SECRET}, **APP)
    assert addresses("azure_blob", {**SETTINGS, **APP}) == (Address(HOST, 443), Address(LOGIN, 443))
    assert azure.sync(source).counts["added"] == 1

    azure.remote.has_role = False
    azure.remote.put("contracts/b.txt", b"made up too")
    problem = azure.problem(source)
    assert "the role “Storage Blob Data Reader” on the container" in problem.next_step


def test_a_person_signs_in(azure: Azure) -> None:
    source = azure.connect({}, **{**APP, "sign_in": "user"})
    service = azure.world.service
    started = service.start_sign_in(source.id)
    assert started.address is not None and "storage.azure.com%2F.default" in started.address

    in_the_browser(azure.remote.microsoft, started.address)
    assert until_over(azure, source).state is SignInState.SIGNED_IN
    assert azure.world.security.secrets.get(secret_name(source.id, SIGN_IN))
    assert azure.sync(source).state == SyncState.FINISHED


def test_missing_consent_names_the_right_permission(azure: Azure) -> None:
    azure.remote.microsoft.token_error = ("invalid_grant", "AADSTS65001: made up")
    problem = azure.problem(azure.connect({CLIENT_SECRET: SECRET}, **APP))
    assert "“user_impersonation” of Azure Storage" in problem.next_step
    assert "Graph" not in problem.next_step


def test_a_key_needs_no_sign_in(azure: Azure) -> None:
    source = azure.connect({ACCOUNT_KEY: KEY})
    with pytest.raises(InvalidInputError):
        azure.world.service.start_sign_in(source.id)
    with pytest.raises(InvalidInputError):
        microsoft_app("azure_blob", SETTINGS)


@pytest.mark.parametrize("key", ["not base64!", base64.b64encode(b"another one").decode()])
def test_a_wrong_key_is_explained_and_never_shown(azure: Azure, key: str) -> None:
    problem = azure.problem(azure.connect({ACCOUNT_KEY: key}))
    assert "does not fit this storage account" in problem.detail
    assert key not in problem.detail + problem.next_step


@pytest.mark.parametrize("field", [ACCOUNT_KEY, SIGNATURE])
def test_a_missing_secret_is_asked_for(azure: Azure, field: str) -> None:
    sign_in = "key" if field == ACCOUNT_KEY else "signature"
    assert "is not on this computer" in azure.problem(azure.connect({}, sign_in=sign_in)).detail


@pytest.mark.parametrize(
    ("code", "says"),
    [
        ("KeyBasedAuthenticationNotPermitted", "does not accept access keys"),
        ("AuthorizationFailure", "network rules of the storage account"),
        ("AuthorizationSourceIPMismatch", "only for other addresses"),
        ("AuthorizationServiceMismatch", "for another service"),
        ("InvalidAuthenticationInfo", "does not accept this sign-in"),
    ],
)
def test_other_refusals_are_explained(azure: Azure, code: str, says: str) -> None:
    source = azure.connect({ACCOUNT_KEY: KEY})
    azure.remote.troubles.append(error(403, code, "made up"))
    assert says in azure.problem(source).detail


# Which file


def test_folders_of_data_lake_storage_are_no_files(azure: Azure) -> None:
    azure.remote.put("contracts", b"", ResourceType="directory")
    azure.remote.put("older", b"", metadata={"hdi_isfolder": "true"})
    azure.remote.put("older/b.txt", b"made up too", ResourceType="file")
    report = azure.sync(azure.connect({ACCOUNT_KEY: KEY}))
    assert report.counts["found"] == 2
    assert azure.paths() == ["contracts/a.txt", "older/b.txt"]


def test_a_name_that_xml_cannot_hold_is_understood(azure: Azure) -> None:
    azure.remote.put("odd\uffff 100%.txt", b"made up too")
    azure.sync(azure.connect({ACCOUNT_KEY: KEY}))
    assert azure.paths() == ["contracts/a.txt", "odd� 100%.txt"]
    assert azure.document("odd� 100%.txt").state_reason is None


def test_an_archived_file_that_is_on_its_way_back(azure: Azure) -> None:
    azure.remote.put("b.txt", b"made up too")
    source = azure.connect({ACCOUNT_KEY: KEY})
    real = azure.remote.answer
    azure.world.security.egress.respond = lambda request: (
        error(409, "BlobBeingRehydrated", "made up")
        if request.url.path.endswith("b.txt")
        else real(request)
    )
    azure.sync(source)
    assert "in an archive" in azure.document("b.txt").state_reason


def test_a_place_on_many_pages(azure: Azure) -> None:
    azure.remote.page_size = 7
    for number in range(40):
        azure.remote.put(f"many/{number:02d} & more.txt", b"%d" % number)
    assert azure.sync(azure.connect({ACCOUNT_KEY: KEY})).counts["added"] == 41


# Where


@pytest.mark.parametrize(
    ("typed", "address"),
    [
        (ACCOUNT, f"https://{HOST}"),
        (f" {HOST} ", f"https://{HOST}"),
        (f"https://{HOST}/", f"https://{HOST}"),
        (f"{ACCOUNT}.z01.blob.storage.azure.net", f"https://{ACCOUNT}.z01.blob.storage.azure.net"),
        (f"{ACCOUNT}.blob.core.chinacloudapi.cn", f"https://{ACCOUNT}.blob.core.chinacloudapi.cn"),
    ],
)
def test_the_account_can_be_typed_in_many_ways(typed: str, address: str) -> None:
    assert check_settings("azure_blob", {"account": typed}).model_dump()["account"] == address


@pytest.mark.parametrize(
    ("settings", "wrong"),
    [
        ({"account": "Contoso Claims"}, "account"),
        ({"account": "http://contosoclaims.blob.core.windows.net"}, "account"),
        ({"account": "https://contosoclaims.blob.core.windows.net/box?sig=made-up"}, "account"),
        ({"account": "https://contosoclaims.example"}, "account"),
        ({"sign_in": "user"}, "client_id, tenant"),
        ({"container": "a/b"}, "container"),
    ],
)
def test_settings_are_checked(settings: dict[str, Any], wrong: str) -> None:
    with pytest.raises(SettingsError) as found:
        check_settings("azure_blob", {**SETTINGS, **settings})
    assert found.value.detail == f"These settings are missing or not valid: {wrong}."


def test_a_token_goes_to_the_account_and_nowhere_else(azure: Azure) -> None:
    source = azure.connect({CLIENT_SECRET: SECRET}, **APP)
    away = httpx.Response(307, headers={"Location": f"https://{LOGIN}/away"})
    azure.remote.troubles.append(away)
    assert "status 307" in azure.problem(source).detail

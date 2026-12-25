"""A person signs in with Microsoft. The browser and Microsoft are made up."""

from __future__ import annotations

import time
from collections.abc import Iterator
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from nx_engine.modules.sources.connect import SIGN_IN, secret_name
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.service import InvalidInputError
from nx_engine.modules.sources.signin import SignIn, SignInState
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests.company import Company
from nx_engine.modules.sources.tests.standin_sharepoint import LOGIN, StandInSharePoint
from nx_engine.modules.sources.tests.test_sharepoint import Office, text


@pytest.fixture
def office() -> Iterator[Office]:
    office = Office()
    office.remote.add(None, "a.txt", text())
    yield office
    office.world.service.connections.close()


def in_the_browser(microsoft: StandInSharePoint, address: str, **changes: str) -> str:
    """What the browser does after the person signed in at Microsoft."""
    asked = {key: values[0] for key, values in parse_qs(urlsplit(address).query).items()}
    microsoft.nonce = asked["nonce"]
    answer = {} if "error" in changes else {"code": "made-up-code"}
    form = {"state": asked["state"], **answer, **changes}
    return httpx.post(asked["redirect_uri"], data=form, timeout=10).text


def until_over(company: Company, source: SourceRow) -> SignIn:
    for _ in range(100):
        now = company.world.service.get_sign_in(source.id)
        if now.state is not SignInState.WAITING:
            return now
        time.sleep(0.1)
    raise AssertionError("it still waits")


def test_a_person_signs_in_and_the_sync_runs(office: Office) -> None:
    source = office.connect(sign_in="user")
    service = office.world.service
    assert service.get_sign_in(source.id).state is SignInState.NOT_SIGNED_IN
    with pytest.raises(ConnectionProblemError, match="Nobody is signed in"):
        service.check_source(source.id)

    started = service.start_sign_in(source.id)
    assert started.state is SignInState.WAITING
    assert started.address is not None
    parts = urlsplit(started.address)
    asked = parse_qs(parts.query)
    assert parts.hostname == LOGIN
    assert urlsplit(asked["redirect_uri"][0]).hostname == "localhost"
    assert asked["code_challenge_method"] == ["S256"]
    assert "https://graph.microsoft.com/.default" in asked["scope"][0]
    assert len(started.address) < 2048, "the app opens no longer address"

    assert "You are signed in" in in_the_browser(office.remote, started.address)
    now = until_over(office, source)
    assert (now.state, now.account) == (SignInState.SIGNED_IN, "sample.person@contoso.example")
    assert office.sync(source).counts["added"] == 1


def test_the_sign_in_is_renewed_by_itself(office: Office) -> None:
    source = office.connect(sign_in="user")
    started = office.world.service.start_sign_in(source.id)
    in_the_browser(office.remote, started.address or "")
    until_over(office, source)
    office.remote.good_tokens.clear()  # The token is over. The sign-in is not.
    before = office.world.security.secrets.get(secret_name(source.id, SIGN_IN)).reveal()
    assert office.sync(source).state == SyncState.FINISHED
    after = office.world.security.secrets.get(secret_name(source.id, SIGN_IN)).reveal()
    assert before != after, "the new token is kept for the next sync"

    office.remote.good_tokens.clear()
    office.remote.token_error = ("invalid_grant", "AADSTS700082: made up")
    report = office.sync(source)
    assert report.state == SyncState.FAILED
    assert "sign in with Microsoft" in str(report.error_next_step)


def test_an_answer_that_belongs_to_nothing_is_refused(office: Office) -> None:
    source = office.connect(sign_in="user")
    started = office.world.service.start_sign_in(source.id)
    in_the_browser(office.remote, started.address or "", state="another")
    assert office.world.service.get_sign_in(source.id).state is not SignInState.SIGNED_IN


def test_the_administrator_has_to_agree_first(office: Office) -> None:
    source = office.connect(sign_in="user")
    started = office.world.service.start_sign_in(source.id)
    page = in_the_browser(
        office.remote,
        started.address or "",
        error="access_denied",
        error_description="AADSTS90094: <script>made up</script>",
    )
    assert "<script>" not in page
    now = until_over(office, source)
    assert now.state is SignInState.FAILED
    assert "administrator has not allowed the app" in str(now.error)
    assert "admin consent" in str(now.next_step)


def test_the_sign_in_goes_with_the_source(office: Office) -> None:
    source = office.connect(sign_in="user")
    started = office.world.service.start_sign_in(source.id)
    in_the_browser(office.remote, started.address or "")
    until_over(office, source)
    office.world.service.remove_source(source.id)
    names = [secret.name for secret in office.world.security.secrets.list()]
    assert names == []


def test_a_folder_needs_no_sign_in(office: Office) -> None:
    source = office.world.add_source(settings={"folder": "/made-up"})
    with pytest.raises(InvalidInputError):
        office.world.service.start_sign_in(source.id)

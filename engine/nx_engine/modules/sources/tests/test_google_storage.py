"""What only Google Cloud Storage does, and how the app signs in with Google. Nothing here ran
against a real account."""

from __future__ import annotations

import io
import json
import tarfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from nx_engine.modules.sources.connect import (
    CLIENT_SECRET,
    KEY_FILE,
    SIGN_IN,
    SettingsError,
    addresses,
    secret_name,
)
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.signin import SignIn, SignInState
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.standin_google import (
    BUCKET,
    CLIENT_ID,
    PERSON,
    PROJECT,
    StandInGoogleStorage,
    error,
    key_file,
)

SCOPE = "https://www.googleapis.com/auth/devstorage.read_only"


@dataclass
class Google(Company):
    remote: StandInGoogleStorage = field(default_factory=StandInGoogleStorage)

    def connect(self, key: str | None = None, **settings: Any) -> SourceRow:
        secrets = {KEY_FILE: key_file() if key is None else key}
        if settings.get("sign_in") == "user":
            secrets = {CLIENT_SECRET: "made-up-secret"}
            settings.setdefault("client_id", CLIENT_ID)
        return self.connect_to(
            self.remote.answer, "google_storage", {"bucket": BUCKET, **settings}, secrets
        )

    def problem(self, source: SourceRow) -> ConnectionProblemError:
        with pytest.raises(ConnectionProblemError) as found:
            self.world.service.check_source(source.id)
        return found.value

    def in_the_browser(self, started: SignIn, **answer: str) -> httpx.Response:
        """What the browser does after the person agreed at Google."""
        asked = {
            name: values[0]
            for name, values in parse_qs(urlsplit(started.address or "").query).items()
        }
        self.remote.login.challenge = asked["code_challenge"]
        self.remote.login.scopes = asked["scope"]
        return httpx.get(asked["redirect_uri"], params={"state": asked["state"], **answer})

    def until_over(self, source: SourceRow) -> SignIn:
        for _ in range(100):
            now = self.world.service.get_sign_in(source.id)
            if now.state is not SignInState.WAITING:
                return now
            time.sleep(0.05)
        raise AssertionError("it still waits")


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> Iterator[Google]:
    google = Google()
    note_waits(google, monkeypatch)
    google.remote.put("a.txt", b"Made-up claim.")
    yield google
    google.world.service.connections.close()


def test_one_token_is_enough_for_a_sync(google: Google) -> None:
    source = google.connect()
    assert google.sync(source).counts["added"] == 1
    (asked,) = google.remote.login.asked
    assert "assertion" in asked, "the key itself never leaves the computer"
    assert addresses("google_storage", source.settings)[1].host == "oauth2.googleapis.com"


def test_a_token_that_is_over_is_renewed(google: Google) -> None:
    source = google.connect()
    real = google.remote.answer
    calls: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if len(calls) == 3:
            google.remote.login.good_tokens.clear()
        return real(request)

    google.world.security.egress.respond = answer
    assert google.sync(source).state == SyncState.FINISHED
    assert len(google.remote.login.asked) == 2


@pytest.mark.parametrize(
    "key",
    ["{}", "not json", key_file(type="authorized_user"), key_file(private_key="PRIVATE made-up")],
)
def test_another_file_than_a_key_file_is_explained_and_never_shown(
    google: Google, key: str
) -> None:
    problem = google.problem(google.connect(key))
    assert "not the key file of a service account" in problem.detail
    assert "PRIVATE" not in problem.detail + problem.next_step


@pytest.mark.parametrize(
    ("code", "text", "wanted"),
    [
        ("invalid_grant", "Invalid JWT Signature.", "deleted or disabled the key"),
        ("invalid_grant", "Invalid grant: account not found", "deleted or disabled the key"),
        (
            "invalid_grant",
            "Invalid JWT: Token must be a short-lived token (60 minutes) and in a reasonable "
            "timeframe. Check your iat and exp values in the JWT claim.",
            "did not accept the time",
        ),
        ("something_new", "Made up", "It says: Made up"),
    ],
)
def test_what_google_says_about_the_key_is_explained(
    google: Google, code: str, text: str, wanted: str
) -> None:
    google.remote.login.error = (code, text)
    problem = google.problem(google.connect())
    assert wanted in problem.detail
    assert problem.next_step


def test_the_api_has_to_be_switched_on(google: Google) -> None:
    source = google.connect()
    google.remote.troubles.append(
        error(403, "accessNotConfigured", "Cloud Storage API has not been used in project 1")
    )
    problem = google.problem(source)
    assert "Cloud Storage API is switched off" in problem.detail
    assert "enable" in problem.next_step


def test_google_says_slow_down_with_another_status(google: Google) -> None:
    source = google.connect()
    google.remote.troubles += [
        error(403, "userRateLimitExceeded", "made up"),
        error(429, "rateLimitExceeded", "made up"),
    ]
    assert google.sync(source).state == SyncState.FINISHED
    assert sum(google.waits) >= 3


def test_a_file_that_is_stored_packed_comes_as_it_is(google: Google) -> None:
    kept = io.BytesIO()
    with tarfile.open(fileobj=kept, mode="w:gz") as archive:
        entry = tarfile.TarInfo("inside.txt")
        entry.size = 14
        archive.addfile(entry, io.BytesIO(b"Made-up claim."))
    google.remote.put("b.tar.gz", kept.getvalue(), contentEncoding="gzip")
    google.remote.delete("a.txt")
    report = google.sync(google.connect())
    assert (report.counts["added"], report.counts["skipped"]) == (1, 0)


def test_the_buckets_come_from_the_project_of_the_key(google: Google) -> None:
    google.remote.put("in/b.txt", b"x", bucket="letters")
    source = google.connect(bucket="")
    service = google.world.service
    assert [p.name for p in service.list_places(source.id)] == [BUCKET, "letters"]
    other = google.connect(bucket="", project="another-project")
    with pytest.raises(ConnectionProblemError, match="no such project"):
        service.list_places(other.id)


def test_a_person_signs_in_and_the_sync_runs(google: Google) -> None:
    source = google.connect(sign_in="user")
    service = google.world.service
    assert service.get_sign_in(source.id).state is SignInState.NOT_SIGNED_IN
    assert "Nobody is signed in to Google" in google.problem(source).detail

    started = service.start_sign_in(source.id)
    address = urlsplit(started.address or "")
    asked = parse_qs(address.query)
    assert (address.scheme, address.hostname) == ("https", "accounts.google.com")
    assert asked["code_challenge_method"] == ["S256"]
    assert asked["scope"] == [f"openid email {SCOPE}"]
    assert "made-up-secret" not in (started.address or "")

    assert "You are signed in" in google.in_the_browser(started, code="made-up").text
    now = google.until_over(source)
    assert (now.state, now.account) == (SignInState.SIGNED_IN, PERSON)
    assert google.sync(source).counts["added"] == 1
    kept = google.world.security.secrets.get(secret_name(source.id, SIGN_IN)).reveal()
    assert json.loads(kept) == {"refresh_token": "made-up-refresh", "account": PERSON}


def test_the_project_is_asked_for_when_a_person_signs_in(google: Google) -> None:
    source = google.connect(sign_in="user", bucket="")
    google.in_the_browser(google.world.service.start_sign_in(source.id), code="made-up")
    google.until_over(source)
    with pytest.raises(ConnectionProblemError, match="which Google Cloud project"):
        google.world.service.list_places(source.id)
    google.world.service.update_source(source.id, settings={"project": PROJECT})
    assert [p.name for p in google.world.service.list_places(source.id)] == [BUCKET]


def test_a_sign_in_that_is_over_asks_for_a_new_one(google: Google) -> None:
    source = google.connect(sign_in="user")
    google.in_the_browser(google.world.service.start_sign_in(source.id), code="made-up")
    google.until_over(source)
    google.remote.login.error = ("invalid_grant", "Token has been expired or revoked.")
    report = google.sync(source)
    assert report.state == SyncState.FAILED
    assert "sign in with Google" in str(report.error_next_step)


def test_a_box_that_was_left_out_is_explained(google: Google) -> None:
    source = google.connect(sign_in="user")
    google.remote.login.left_out = SCOPE
    google.in_the_browser(google.world.service.start_sign_in(source.id), code="made-up")
    now = google.until_over(source)
    assert now.state is SignInState.FAILED
    assert "tick the box" in str(now.next_step)


def test_who_says_no_at_google_is_not_signed_in(google: Google) -> None:
    source = google.connect(sign_in="user")
    page = google.in_the_browser(
        google.world.service.start_sign_in(source.id), error="access_denied"
    )
    assert "You are not signed in" in page.text
    now = google.until_over(source)
    assert now.state is SignInState.FAILED
    assert "Nobody allowed the app" in str(now.error)


def test_an_answer_that_belongs_to_nothing_is_refused(google: Google) -> None:
    source = google.connect(sign_in="user")
    started = google.world.service.start_sign_in(source.id)
    page = google.in_the_browser(started, state="another", code="made-up")
    assert page.status_code == 400
    assert google.world.service.get_sign_in(source.id).state is SignInState.WAITING


def test_a_client_id_has_the_form_of_google(google: Google) -> None:
    for client_id in ("", "1234", "https://apps.googleusercontent.com"):
        with pytest.raises(SettingsError, match="client_id"):
            google.connect(sign_in="user", client_id=client_id)

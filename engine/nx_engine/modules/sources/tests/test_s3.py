"""What only Amazon S3 does, against a made-up one. Nothing here ran against a real account."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha1
from importlib.resources import files
from pathlib import Path
from typing import Any

import httpx
import pytest
from botocore.credentials import SSOProvider
from moto.sts.models import sts_backends

from nx_engine.contracts.security import EgressPurpose
from nx_engine.modules.sources.connect import (
    SECRET_KEY,
    Address,
    SettingsError,
    addresses,
    check_settings,
)
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.sync import SyncState
from nx_engine.modules.sources.tests.company import Company, note_waits
from nx_engine.modules.sources.tests.standin_s3 import (
    BUCKET,
    HOST,
    REGION,
    STS,
    StandInS3,
    error,
    policies_in,
)

EVERYTHING = {
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}],
}
KEYS = {"region": REGION, "key_id": "AKIAMADEUP", "bucket": BUCKET}
GUIDE = (files("nx_engine.modules.sources") / "guides" / "s3.md").read_text(encoding="utf-8")


@dataclass
class Amazon(Company):
    remote: StandInS3 = field(default_factory=StandInS3)

    def connect(self, secret: str = "made-up", **settings: Any) -> SourceRow:
        return self.connect_to(
            self.remote.answer, "s3", {**KEYS, **settings}, {SECRET_KEY: secret} if secret else {}
        )

    def problem(self, source: SourceRow) -> ConnectionProblemError:
        with pytest.raises(ConnectionProblemError) as found:
            self.world.service.check_source(source.id)
        return found.value


@pytest.fixture
def amazon(monkeypatch: pytest.MonkeyPatch) -> Iterator[Amazon]:
    amazon = Amazon()
    note_waits(amazon, monkeypatch)
    yield amazon


@pytest.fixture
def profiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The files of the AWS command line, which are not the ones of this computer."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setattr(SSOProvider, "_SSO_TOKEN_CACHE_DIR", str(tmp_path / "sso"))
    return tmp_path


# The policy of the guide


def test_the_policy_of_the_guide_is_enough(amazon: Amazon) -> None:
    """The second acceptance criterion. moto checks the signature and the policy."""
    whole, _ = policies_in(GUIDE)
    amazon.remote.put("contracts/a.txt", b"made up")
    amazon.remote.put("letters/b.txt", b"made up too")
    key_id, secret = amazon.remote.new_user(whole)
    with amazon.remote.checks_rights():
        source = amazon.connect(secret, key_id=key_id)
        report = amazon.sync(source)
        assert (report.state, report.counts["added"]) == (SyncState.FINISHED, 2)
        # Without the right to list all buckets, the one that is named can still be opened.
        (place,) = amazon.world.service.list_places(source.id)
        folders = amazon.world.service.list_places(source.id, place.id)
        assert [folder.name for folder in folders] == ["contracts", "letters"]
        wrong = amazon.connect(f"{secret[:-1]}!", key_id=key_id)
        assert "does not belong to the access key ID" in amazon.problem(wrong).detail


@pytest.mark.parametrize(("number", "prefix"), [(0, ""), (1, "contracts/")])
def test_no_question_needs_more_than_the_policy(amazon: Amazon, number: int, prefix: str) -> None:
    amazon.remote.put("contracts/a.txt", b"made up")
    amazon.remote.put("contracts/in/b.txt", b"made up too")
    amazon.remote.policy = policies_in(GUIDE)[number]
    source = amazon.connect(prefix=prefix)
    assert amazon.sync(source).counts["added"] == 2
    amazon.remote.put("contracts/a.txt", b"another one")
    assert amazon.sync(source).counts["changed"] == 1
    assert set(amazon.remote.actions) == {"s3:ListBucket", "s3:GetObject"}

    outside = amazon.connect(prefix="letters/")
    if number:
        problem = amazon.problem(outside)
        assert f"“s3:ListBucket” on arn:aws:s3:::{BUCKET}" in problem.next_step
        assert "names that start with “letters/”" in problem.next_step


def test_a_key_of_the_company_that_may_not_be_used_is_named(amazon: Amazon) -> None:
    amazon.remote.put("a.txt", b"made up")
    source = amazon.connect()
    real = amazon.remote.answer
    key = "arn:aws:kms:eu-central-1:123456789012:key/made-up"
    text = f"User: made-up is not authorized to perform: kms:Decrypt on resource: {key} because"
    amazon.world.security.egress.respond = lambda request: (
        error(403, "AccessDenied", text) if request.url.path.endswith("a.txt") else real(request)
    )
    problem = amazon.problem(source)
    assert "protected by its key in AWS KMS" in problem.detail
    assert f"“kms:Decrypt” on {key}." in problem.next_step


# Which file


def test_only_the_newest_version_is_read(amazon: Amazon) -> None:
    store = amazon.remote.store
    store.put_bucket_versioning(BUCKET, "Enabled")
    for content in (b"first", b"second", b"third"):
        amazon.remote.put("a.txt", content)
    amazon.remote.put("gone.txt", b"made up")
    amazon.remote.delete("gone.txt")
    amazon.sync(amazon.connect())
    assert amazon.paths() == ["a.txt"]
    assert amazon.world.artifacts.files[amazon.document("a.txt").digest] == b"third"


def test_a_file_that_was_brought_back_from_the_archive_is_read(amazon: Amazon) -> None:
    line = (
        '<Contents><Key>{}</Key><Size>7</Size><ETag>"1"</ETag><StorageClass>{}</StorageClass>'
        "{}</Contents>"
    )
    back = (
        "<RestoreStatus><IsRestoreInProgress>false</IsRestoreInProgress>"
        "<RestoreExpiryDate>2026-04-01T00:00:00.000Z</RestoreExpiryDate></RestoreStatus>"
    )
    coming = "<RestoreStatus><IsRestoreInProgress>true</IsRestoreInProgress></RestoreStatus>"
    lines = [
        line.format("back.txt", "GLACIER", back),
        line.format("coming.txt", "GLACIER", coming),
        line.format("quick.txt", "GLACIER_IR", ""),
        line.format("deep.txt", "DEEP_ARCHIVE", ""),
    ]

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".txt"):
            content = request.url.path.encode()
            return httpx.Response(200, stream=httpx.ByteStream(content))
        assert request.headers["x-amz-optional-object-attributes"] == "RestoreStatus"
        inner = "<IsTruncated>false</IsTruncated>" + "".join(lines)
        return httpx.Response(200, text=f"<ListBucketResult>{inner}</ListBucketResult>")

    source = amazon.connect()
    amazon.world.security.egress.respond = answer
    report = amazon.sync(source)
    assert report.counts["added"] == 2
    skipped = {path for path in amazon.paths() if amazon.document(path).state_reason}
    assert skipped == {"coming.txt", "deep.txt"}


def test_a_class_that_hides_its_archive_is_noticed_when_the_file_is_opened(amazon: Amazon) -> None:
    amazon.remote.put("a.txt", b"made up")
    amazon.remote.put("b.txt", b"made up too", storage="INTELLIGENT_TIERING")
    source = amazon.connect()
    real = amazon.remote.answer
    amazon.world.security.egress.respond = lambda request: (
        error(403, "InvalidObjectState", "made up")
        if request.url.path.endswith("b.txt")
        else real(request)
    )
    assert amazon.sync(source).counts["added"] == 1
    assert "in an archive" in amazon.document("b.txt").state_reason


# Where


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(
            301,
            headers={"x-amz-bucket-region": "us-west-2"},
            text="<Error><Code>PermanentRedirect</Code></Error>",
        ),
        error(400, "AuthorizationHeaderMalformed", "made up", Region="us-west-2"),
    ],
)
def test_a_bucket_in_another_region_is_explained(amazon: Amazon, answer: httpx.Response) -> None:
    source = amazon.connect()
    amazon.remote.troubles.append(answer)
    problem = amazon.problem(source)
    assert problem.detail == (
        f"The bucket “{BUCKET}” is in the region us-west-2, and this source asks in {REGION}."
    )
    assert "set the region to us-west-2" in problem.next_step


def test_choosing_a_bucket_brings_its_region_along(amazon: Amazon) -> None:
    source = amazon.connect(bucket="")
    amazon.remote.troubles.append(
        httpx.Response(
            200,
            text="<ListAllMyBucketsResult><Buckets><Bucket><Name>far</Name>"
            "<BucketRegion>us-west-2</BucketRegion></Bucket></Buckets></ListAllMyBucketsResult>",
        )
    )
    (place,) = amazon.world.service.list_places(source.id)
    assert place.settings == {"bucket": "far", "prefix": "", "region": "us-west-2"}
    changed = amazon.world.service.update_source(source.id, settings=place.settings)
    ((address, is_allowed),) = amazon.world.service.connections.addresses(changed)
    # Another address is another question for the user.
    assert (address.host, is_allowed) == ("s3.us-west-2.amazonaws.com", False)
    assert HOST not in {rule.host for rule in amazon.world.security.egress.rules()}
    assert amazon.problem(changed).reason == "address_refused"


def test_a_store_in_the_own_network(amazon: Amazon) -> None:
    amazon.world.security.egress.names["minio.company.example"] = ["10.0.0.5"]
    amazon.remote.put("a.txt", b"made up")
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(f"{request.url.scheme}://{request.url.netloc.decode()}")
        assert f"/{REGION}/s3/aws4_request" in request.headers["authorization"]
        request.headers["host"] = HOST  # moto finds the bucket by it.
        return amazon.remote.answer(request)

    settings = {"store": "inside", "address": "http://minio.company.example:9000/"}
    source = amazon.connect_to(answer, "s3", {**KEYS, **settings}, {SECRET_KEY: "made-up"})
    assert amazon.sync(source).counts["added"] == 1
    assert set(asked) == {"http://minio.company.example:9000"}
    (rule,) = amazon.world.security.egress.rules()
    assert (rule.host, rule.port, rule.internal) == ("minio.company.example", 9000, True)
    assert addresses("s3", {**KEYS, **settings})[0].name == "minio.company.example:9000"


@pytest.mark.parametrize(
    ("settings", "wrong"),
    [
        ({"key_id": ""}, "key_id"),
        ({"sign_in": "profile"}, "profile"),
        ({"store": "internet"}, "address"),
        ({"store": "internet", "address": "https://user:word@a.example"}, "address"),
        ({"store": "internet", "address": "https://a.example/bucket"}, "address"),
        ({"region": "eu-central-1/.."}, "region"),
        ({"bucket": "a/b"}, "bucket"),
        ({"role": "reader"}, "role"),
        ({"secret_key": "in the wrong place"}, "secret_key"),
    ],
)
def test_settings_are_checked(settings: dict[str, Any], wrong: str) -> None:
    with pytest.raises(SettingsError) as found:
        check_settings("s3", {**KEYS, **settings})
    assert found.value.detail == f"These settings are missing or not valid: {wrong}."


def test_a_region_in_another_part_of_the_world_has_another_address() -> None:
    def host(region: str) -> str:
        return addresses("s3", {**KEYS, "region": region})[0].host

    assert host("us-east-1") == "s3.us-east-1.amazonaws.com"
    assert host("cn-north-1") == "s3.cn-north-1.amazonaws.com.cn"
    assert host("eusc-de-east-1") == "s3.eusc-de-east-1.amazonaws.eu"


# Who


@pytest.mark.parametrize(
    ("code", "says"),
    [
        ("InvalidAccessKeyId", "does not know the access key ID"),
        ("SignatureDoesNotMatch", "does not belong to the access key ID"),
        ("ExpiredToken", "were made for a short time"),
        ("RequestTimeTooSkewed", "clock of this computer is wrong"),
    ],
)
def test_a_problem_with_the_keys_is_explained(amazon: Amazon, code: str, says: str) -> None:
    source = amazon.connect()
    amazon.remote.troubles.append(error(403, code, "made up"))
    assert says in amazon.problem(source).detail


def test_a_missing_secret_is_asked_for(amazon: Amazon) -> None:
    assert "is not on this computer" in amazon.problem(amazon.connect("")).detail


def test_a_role_is_taken_and_taken_again(amazon: Amazon) -> None:
    remote = amazon.remote
    remote.put("a.txt", b"made up")
    role = "arn:aws:iam::123456789012:role/reader"
    times: list[int] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host != STS:
            assert request.headers["x-amz-security-token"]
            return remote.answer(request)
        assert request.method == "POST"
        times.append(1)
        assert b"RoleSessionName=NxFineTuningApp" in request.read()
        assert b"ExternalId=made-up-too" in request.read()
        answer = remote.answer(request)
        # Good for ten minutes, so it is too old for the next question already.
        soon = (datetime.now(UTC) + timedelta(minutes=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
        root = answer.read().decode()
        start, _, rest = root.partition("<Expiration>")
        text = f"{start}<Expiration>{soon}</Expiration>{rest.partition('</Expiration>')[2]}"
        return httpx.Response(200, text=text)

    settings = {**KEYS, "role": role, "external_id": "made-up-too"}
    source = amazon.connect_to(answer, "s3", settings, {SECRET_KEY: "made-up"})
    assert {address.host for address in addresses("s3", settings)} == {HOST, STS}
    assert amazon.sync(source).counts["added"] == 1
    assert len(times) > 1
    assert sts_backends["123456789012"]["aws"].assumed_roles[-1].role_arn == role


def test_a_role_that_does_not_let_the_app_in_is_explained(amazon: Amazon) -> None:
    role = "arn:aws:iam::123456789012:role/reader"
    source = amazon.connect(role=role)
    text = (
        "<ErrorResponse><Error><Type>Sender</Type><Code>AccessDenied</Code><Message>made up"
        "</Message></Error></ErrorResponse>"
    )
    amazon.world.security.egress.respond = lambda _: httpx.Response(403, text=text)
    problem = amazon.problem(source)
    assert role in problem.detail
    assert "sts:AssumeRole" in problem.next_step


def test_a_profile_with_keys(amazon: Amazon, profiles: Path) -> None:
    (profiles / "credentials").write_text(
        "[claims]\naws_access_key_id = AKIAPROFILE\naws_secret_access_key = made-up\n"
    )
    amazon.remote.put("a.txt", b"made up")
    source = amazon.connect("", sign_in="profile", profile="claims", key_id="")
    assert amazon.sync(source).counts["added"] == 1
    assert "Credential=AKIAPROFILE/" in amazon.remote.calls[0].headers["authorization"]


def test_a_profile_that_builds_on_another_one_names_its_addresses(
    amazon: Amazon, profiles: Path
) -> None:
    (profiles / "config").write_text(
        "[profile claims]\nrole_arn = arn:aws:iam::123456789012:role/reader\n"
        "source_profile = me\n[profile me]\nsso_session = company\nsso_account_id = 123456789012\n"
        "sso_role_name = staff\n[sso-session company]\nsso_region = eu-west-1\n"
        "sso_start_url = https://company.example/start\n"
    )
    settings = {**KEYS, "sign_in": "profile", "profile": "claims"}
    assert addresses("s3", settings) == (
        Address(HOST, 443),
        Address(STS, 443),
        Address("portal.sso.eu-west-1.amazonaws.com", 443),
        Address("oidc.eu-west-1.amazonaws.com", 443),
    )


def test_a_single_sign_on(amazon: Amazon, profiles: Path) -> None:
    start = "https://company.example/start"
    (profiles / "config").write_text(
        f"[profile claims]\nsso_start_url = {start}\nsso_region = eu-west-1\n"
        "sso_account_id = 123456789012\nsso_role_name = staff\n"
    )
    amazon.remote.put("a.txt", b"made up")
    source = amazon.connect("", sign_in="profile", profile="claims")
    problem = amazon.problem(source)
    assert (
        problem.next_step == "Run “aws sso login --profile claims” in a terminal, then try again."
    )

    # What “aws sso login” leaves behind.
    (profiles / "sso").mkdir()
    end = (datetime.now(UTC) + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    token = {"startUrl": start, "region": "eu-west-1", "accessToken": "made-up", "expiresAt": end}
    name = sha1(start.encode(), usedforsecurity=False).hexdigest()
    (profiles / "sso" / f"{name}.json").write_text(json.dumps(token))
    real = amazon.remote.answer

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host != "portal.sso.eu-west-1.amazonaws.com":
            assert "Credential=ASIAMADEUP/" in request.headers["authorization"]
            return real(request)
        assert request.headers["x-amz-sso_bearer_token"] == "made-up"
        until = int((datetime.now(UTC) + timedelta(hours=1)).timestamp() * 1000)
        keys = {"accessKeyId": "ASIAMADEUP", "secretAccessKey": "x", "sessionToken": "y"}
        return httpx.Response(200, json={"roleCredentials": {**keys, "expiration": until}})

    amazon.world.security.egress.respond = answer
    assert amazon.sync(source).counts["added"] == 1


@pytest.mark.parametrize(
    ("config", "says"),
    [
        ("mfa_serial = arn:aws:iam::123456789012:mfa/me\nsource_profile = me", "asks for a code"),
        ("credential_source = Ec2InstanceMetadata", "from the computer in the cloud"),
        ("source_profile = nobody", "nobody"),
    ],
)
def test_a_profile_that_cannot_work_is_explained(
    amazon: Amazon, profiles: Path, config: str, says: str
) -> None:
    (profiles / "config").write_text(
        f"[profile claims]\nrole_arn = arn:aws:iam::123456789012:role/reader\n{config}\n"
    )
    source = amazon.connect("", sign_in="profile", profile="claims")
    problem = amazon.problem(source)
    assert says in problem.detail
    assert "another profile" in problem.next_step


def test_a_profile_that_is_not_there_is_explained(amazon: Amazon, profiles: Path) -> None:
    source = amazon.connect("", sign_in="profile", profile="nobody")
    assert "nobody" in amazon.problem(source).detail


def test_botocore_never_opens_a_connection_by_itself(
    amazon: Amazon, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every question of the sign-in goes through the network guard, or is refused there."""

    def opened(*_: Any, **__: Any) -> None:
        raise AssertionError("botocore opened a connection")

    monkeypatch.setattr("botocore.httpsession.URLLib3Session.send", opened)
    source = amazon.connect(role="arn:aws:iam::123456789012:role/reader")
    for rule in list(amazon.world.security.egress.rules()):
        if rule.host == STS:
            assert rule.purpose is EgressPurpose.SOURCE_SYNC
            amazon.world.security.egress.take_back(rule.id)
    assert amazon.problem(source).reason == "address_refused"

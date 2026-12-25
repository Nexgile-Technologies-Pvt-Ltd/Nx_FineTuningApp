"""Who the app is for Amazon: a pair of keys, a profile of the AWS command line, or a role.

botocore, the library of Amazon, reads the profiles and renews what ends. It never opens a
connection here: each question it has goes through the network guard, and only the services for
signing in may be asked. ``s3.py`` reads the files, and uses from here the keys alone.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Generator, Iterator, Mapping
from functools import lru_cache, partial
from typing import TYPE_CHECKING, Any, NamedTuple

import httpx

from nx_engine.contracts.security import (
    EgressPurpose,
    EgressRefusedError,
    SecretNeedsEntryError,
    SecretNotFoundError,
    Security,
)
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.connectors.web import refused

if TYPE_CHECKING:
    from botocore.credentials import Credentials  # egress: types only
    from botocore.session import Session  # egress: types only

_TIMEOUT_SECONDS = 30.0
_SESSION_NAME = "NxFineTuningApp"
"""The administrator sees it in the records of Amazon."""
_SIGN_IN_SERVICES = frozenset({"sts", "sso", "sso-oidc"})


class Keys(NamedTuple):
    access_key: str
    secret_key: str
    token: str | None


class Endpoint(NamedTuple):
    host: str
    partition: str
    """The first part of each ARN after ``arn:``. Most of the world is ``aws``."""


class AwsSignIn:
    """Gives keys that are still good."""

    def __init__(
        self,
        security: Security,
        *,
        region: str,
        key_id: str | None = None,
        secret_name: str | None = None,
        profile: str | None = None,
        role: str | None = None,
        external_id: str | None = None,
    ) -> None:
        """Either ``key_id`` and ``secret_name``, or ``profile``. ``role`` can come on top."""
        self._security = security
        self._region = region
        self._key_id = key_id
        self._secret_name = secret_name
        self._profile = profile
        self._role = role
        self._external_id = external_id
        self._http = security.egress.client(EgressPurpose.SOURCE_SYNC, timeout=_TIMEOUT_SECONDS)
        self._credentials: Credentials | None = None
        self._lock = threading.Lock()

    def keys(self) -> Keys:
        from botocore.exceptions import (  # egress: names of errors
            BotoCoreError,
            ClientError,
        )

        with self._lock:
            try:
                if self._credentials is None:
                    self._credentials = self._open()
                found = self._credentials.get_frozen_credentials()
            except EgressRefusedError as error:
                raise refused(error) from None
            except httpx.TransportError as error:
                raise ConnectionProblemError(
                    "The sign-in service of Amazon does not answer.",
                    "Check your connection, then try again.",
                    code="no_answer",
                ) from error
            except ClientError as error:
                raise self._explain(error) from error
            except BotoCoreError as error:
                raise self._profile_problem(error) from error
        return Keys(found.access_key, found.secret_key, found.token)

    def close(self) -> None:
        self._http.close()

    def _open(self) -> Credentials:
        from botocore import credentials  # egress: its calls go through _send

        session = _session(self._profile)
        session.set_config_variable("region", self._region)
        session.register("before-send", self._send)
        base = self._from_profile(session) if self._profile else self._from_keys()
        if self._role is None:
            return base
        extra = {"RoleSessionName": _SESSION_NAME}
        if self._external_id:
            extra["ExternalId"] = self._external_id
        fetcher = credentials.AssumeRoleCredentialFetcher(
            client_creator=partial(session.create_client, region_name=self._region),
            source_credentials=base,
            role_arn=self._role,
            extra_args=extra,
        )
        return credentials.DeferredRefreshableCredentials(
            refresh_using=fetcher.fetch_credentials, method="assume-role"
        )

    def _from_keys(self) -> Credentials:
        from botocore.credentials import Credentials  # egress: only holds two texts

        assert self._secret_name is not None
        try:
            secret = self._security.secrets.get(self._secret_name).reveal()
        except (SecretNotFoundError, SecretNeedsEntryError):
            raise ConnectionProblemError(
                "The secret access key of this source is not on this computer.",
                "Open this source, choose Change, and enter the secret access key.",
                code="secret_needed",
            ) from None
        return Credentials(self._key_id, secret)

    def _from_profile(self, session: Session) -> Credentials:
        for part in _chain(session, self._profile):
            if "mfa_serial" in part:
                raise _not_usable(
                    f"The profile “{self._profile}” asks for a code from your phone each time, "
                    "and a sync has nobody to ask."
                )
            if part.get("credential_source") in {"Ec2InstanceMetadata", "EcsContainer"}:
                raise _not_usable(
                    f"The profile “{self._profile}” takes its keys from the computer in the "
                    "cloud that it runs on. The app does not do that."
                )
        resolver = session.get_component("credential_provider")
        for asks_the_network_itself in ("iam-role", "container-role"):
            resolver.remove(asks_the_network_itself)
        found = session.get_credentials()
        if found is None:
            raise _not_usable(f"The profile “{self._profile}” holds no keys and no sign-in.")
        return found

    def _send(self, request: Any, event_name: str, **_: Any) -> Any:
        """botocore asks for this before each request, and then sends nothing itself."""
        from botocore.awsrequest import AWSResponse  # egress: only holds an answer

        service = event_name.split(".")[1]
        if service not in _SIGN_IN_SERVICES:
            raise RuntimeError(f"botocore wanted to ask “{service}”.")
        headers = {
            name: value.decode("latin-1") if isinstance(value, bytes) else str(value)
            for name, value in request.headers.items()
        }
        response = self._http.request(
            request.method, request.url, content=request.body, headers=headers
        )
        return AWSResponse(
            request.url, response.status_code, dict(response.headers), _Raw(response.content)
        )

    def _explain(self, error: Any) -> ConnectionProblemError:
        details = error.response.get("Error", {})
        code, message = str(details.get("Code", "")), str(details.get("Message", ""))
        about_keys = explain_keys(code)
        if about_keys is not None:
            return about_keys
        if code in {"UnauthorizedException", "InvalidGrantException", "ExpiredTokenException"}:
            return self._sign_in_again()
        if code in {"AccessDenied", "ForbiddenException"} and self._role:
            return ConnectionProblemError(
                f"The app may not take the role {self._role}.",
                "Ask the administrator for the permission “sts:AssumeRole” on this role, and "
                "to name you in the trust policy of the role. If the role asks for an "
                "external ID, enter it under Change.",
                code="not_allowed",
            )
        first = self._security.secrets.mask(message)[:300]
        return ConnectionProblemError(
            f"Amazon did not let the app sign in ({code or 'no code'}). It says: "
            f"{first or 'nothing more'}",
            "Show this message to your administrator.",
            code="not_allowed",
        )

    def _profile_problem(self, error: Exception) -> ConnectionProblemError:
        if "SSO" in type(error).__name__ or "sso" in str(error).lower():
            return self._sign_in_again()
        return _not_usable(self._security.secrets.mask(str(error))[:300])

    def _sign_in_again(self) -> ConnectionProblemError:
        name = f" --profile {self._profile}" if self._profile else ""
        return ConnectionProblemError(
            "The single sign-on of your AWS profile is over.",
            f"Run “aws sso login{name}” in a terminal, then try again.",
            code="sign_in_needed",
        )


class SigV4Auth(httpx.Auth):
    """Signs each question, again when it is asked again. A signature is good for some minutes.

    https://docs.aws.amazon.com/AmazonS3/latest/API/sig-v4-authenticating-requests.html"""

    def __init__(self, sign_in: AwsSignIn, region: str) -> None:
        self._sign_in = sign_in
        self._region = region

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        from botocore.auth import S3SigV4Auth  # egress: only makes a signature
        from botocore.awsrequest import AWSRequest  # egress: only holds a question

        ours = {name: value for name, value in request.headers.items() if name.startswith("x-amz-")}
        question = AWSRequest(method=request.method, url=str(request.url), headers=ours)
        S3SigV4Auth(self._sign_in.keys(), "s3", self._region).add_auth(question)
        request.headers.update(dict(question.headers.items()))
        yield request


@lru_cache(maxsize=256)
def endpoint(service: str, region: str) -> Endpoint:
    """Where a service answers in a region, from the list that botocore brings along."""
    listed = _session(None).get_component("data_loader").load_data("partitions")["partitions"]
    for partition in listed:
        if region in partition["regions"] or re.match(partition["regionRegex"], region):
            suffix = partition["outputs"]["dnsSuffix"]
            return Endpoint(f"{service}.{region}.{suffix}", str(partition["id"]))
    return Endpoint(f"{service}.{region}.amazonaws.com", "aws")


def sign_in_hosts(region: str, profile: str | None, role: str | None) -> tuple[str, ...]:
    """The computers that the sign-in needs. A profile says in its own file how it signs in."""
    hosts = [endpoint("sts", region).host] if role else []
    for part in _chain(_session(profile), profile) if profile else ():
        if "role_arn" in part:
            hosts.append(endpoint("sts", region).host)
        if "sso_region" in part:
            hosts.append(endpoint("portal.sso", part["sso_region"]).host)
            hosts.append(endpoint("oidc", part["sso_region"]).host)
    return tuple(dict.fromkeys(hosts))


def explain_keys(code: str) -> ConnectionProblemError | None:
    """What is wrong with the keys, for the codes that S3 and STS share."""
    if code in {"InvalidAccessKeyId", "InvalidClientTokenId", "UnrecognizedClientException"}:
        return ConnectionProblemError(
            "The store does not know the access key ID, or it was switched off.",
            "Compare it with the one from your administrator, and enter it again under Change.",
            code="keys_not_valid",
        )
    if code == "SignatureDoesNotMatch":
        return ConnectionProblemError(
            "The secret access key does not belong to the access key ID.",
            "Enter both again under Change. Look for a space at the start or at the end.",
            code="keys_not_valid",
        )
    if code in {"ExpiredToken", "InvalidToken", "TokenRefreshRequired"}:
        return ConnectionProblemError(
            "The keys were made for a short time, and that time is over.",
            "Use keys that stay, a profile, or a role. The app then renews what ends.",
            code="keys_not_valid",
        )
    if code == "RequestTimeTooSkewed":
        return ConnectionProblemError(
            "The clock of this computer is wrong by more than 15 minutes, so the store refuses "
            "its questions.",
            "Set the clock of this computer, then try again.",
            code="clock_wrong",
        )
    return None


class _Raw:
    def __init__(self, content: bytes) -> None:
        self._content = content

    def stream(self, *_: Any, **__: Any) -> Iterator[bytes]:
        yield self._content


def _session(profile: str | None) -> Session:
    from botocore.session import Session  # egress: its calls go through AwsSignIn._send

    return Session(profile=profile)


def _chain(session: Session, name: str | None) -> list[Mapping[str, str]]:
    """The profile, and the profiles that it builds on. The files belong to the user."""
    from botocore.exceptions import BotoCoreError  # egress: names of errors

    try:
        everything = session.full_config
    except BotoCoreError:
        return []
    profiles, sessions = everything.get("profiles", {}), everything.get("sso_sessions", {})
    found: list[Mapping[str, str]] = []
    passed = set[str | None]()
    while name in profiles and name not in passed:
        passed.add(name)
        profile = profiles[name]
        found.append({**sessions.get(profile.get("sso_session"), {}), **profile})
        name = profile.get("source_profile")
    return found


def _not_usable(why: str) -> ConnectionProblemError:
    return ConnectionProblemError(
        why,
        "Choose another profile of the AWS command line, or enter keys.",
        code="profile_not_usable",
    )

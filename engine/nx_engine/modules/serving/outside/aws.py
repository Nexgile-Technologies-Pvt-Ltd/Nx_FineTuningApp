"""The account of the customer at Amazon.

botocore, the library of Amazon, knows the services, reads the profiles of the command line and
renews what ends. It never opens a connection here: each request goes through the network guard.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from functools import partial
from typing import TYPE_CHECKING, Any

import httpx

from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.serving import PlaceKind, ServingError
from nx_engine.modules.serving.outside.base import (
    PlaceError,
    PlaceRightsError,
    PlaceUnreachableError,
    RefusedThereError,
)
from nx_engine.modules.serving.outside.settings import AwsSettings

if TYPE_CHECKING:
    from botocore.credentials import Credentials  # egress: types only
    from botocore.session import Session  # egress: types only

SESSION_NAME = "NxFineTuningApp"
"""The administrator sees it in the records of Amazon."""
QUESTIONS = frozenset({"bedrock-runtime", "sagemaker-runtime"})  # llm: names of services
"""As botocore calls them in its events."""
SERVICES = {
    PlaceKind.BEDROCK: ("bedrock", "bedrock-runtime"),  # llm: names of services
    PlaceKind.SAGEMAKER: ("sagemaker", "sagemaker-runtime"),
}
"""One for the work, and one for questions."""
SECONDS = httpx.Timeout(60.0, connect=10.0)
ANSWER_SECONDS = httpx.Timeout(600.0, connect=10.0)
"""A model that nobody has asked for a while is loaded first."""

OTHER_NAMES = {
    # https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazons3.html
    "s3:HeadObject": "s3:GetObject",
    "s3:HeadBucket": "s3:ListBucket",
    "s3:ListObjectsV2": "s3:ListBucket",
    "s3:ListObjectVersions": "s3:ListBucketVersions",
    "s3:ListMultipartUploads": "s3:ListBucketMultipartUploads",
    "s3:CreateMultipartUpload": "s3:PutObject",
    "s3:UploadPart": "s3:PutObject",
    "s3:CompleteMultipartUpload": "s3:PutObject",
    "s3:DeleteObjects": "s3:DeleteObject",
}
"""The permission of a call, where it is not simply the name of the call."""
_PERMISSION = re.compile(r"not authorized to perform:? ?([a-z0-9-]+:[A-Za-z]+)")
_NO_RIGHTS = re.compile(r"AccessDenied|Forbidden|Unauthori[sz]ed|^403$")
_BAD_KEYS = {
    "InvalidAccessKeyId": "Amazon does not know the access key ID, or it was switched off.",
    "InvalidClientTokenId": "Amazon does not know the access key ID, or it was switched off.",
    "UnrecognizedClientException": "Amazon does not know the access key ID, or it was switched off.",
    "SignatureDoesNotMatch": "The secret access key does not belong to the access key ID.",
    "InvalidSignatureException": "The secret access key does not belong to the access key ID.",
    "ExpiredToken": "The sign-in at Amazon is over.",
    "ExpiredTokenException": "The sign-in at Amazon is over.",
    "InvalidToken": "The sign-in at Amazon is over.",
    "RequestTimeTooSkewed": "The clock of this computer is wrong by more than 15 minutes.",
}


class Aws:
    """One account in one region. For all threads."""

    def __init__(self, security: Security, settings: AwsSettings, secret_name: str) -> None:
        self._security = security
        self._settings = settings
        self._secret_name = secret_name
        egress = security.egress
        self._http = egress.client(EgressPurpose.EXPORT, timeout=SECONDS)
        self._asking = egress.client(EgressPurpose.MODEL_CALL, timeout=ANSWER_SECONDS)
        self._lock = threading.Lock()
        self._session: Session | None = None
        self._clients: dict[str, Any] = {}

    @property
    def region(self) -> str:
        return self._settings.region

    def close(self) -> None:
        self._http.close()
        self._asking.close()

    def client(self, service: str) -> Any:
        """A client of botocore. `call` explains its errors."""
        with self._lock:
            if service not in self._clients:
                session = self._signed_in()
                self._clients[service] = session.create_client(
                    service,
                    region_name=self._settings.region,
                    config=_config(),
                )
            return self._clients[service]

    def call(self, service: str, call: str, what: str, **more: Any) -> Any:
        """One call, by its name in botocore, such as "head_object". Raises ServingError, and
        `what` begins its sentence."""
        from botocore import exceptions  # egress: names of errors

        try:
            return getattr(self.client(service), call)(**more)
        except (exceptions.ClientError, exceptions.BotoCoreError, httpx.TransportError) as error:
            raise explained(error, service, what) from None

    def keys(self) -> Any:
        """Those that count now, for a signature that is no call of botocore. One piece, because
        they can renew themselves at any moment."""
        from botocore import exceptions  # egress: names of errors

        with self._lock:
            session = self._signed_in()
        try:
            return session.get_credentials().get_frozen_credentials()
        except (exceptions.ClientError, exceptions.BotoCoreError, httpx.TransportError) as error:
            raise explained(error, "sts", "The sign-in") from None

    def address(self, service: str) -> str:
        """Where a service answers in this region."""
        return str(self.client(service).meta.endpoint_url)

    # --- signing in ---

    def _signed_in(self) -> Session:
        if self._session is not None:
            return self._session
        from botocore import credentials  # egress: its calls go through _send
        from botocore.exceptions import BotoCoreError  # egress: the name of an error
        from botocore.session import Session  # egress: its calls go through _send

        wanted = self._settings
        try:
            session = Session(profile=wanted.profile)
            session.set_config_variable("region", wanted.region)
            session.set_config_variable("sts_regional_endpoints", "regional")
            session.register("before-send", self._send)
            if wanted.key_id is not None:
                secret = self._security.secrets.get(self._secret_name)
                session.set_credentials(wanted.key_id, secret.reveal())
            else:
                resolver = session.get_component("credential_provider")
                for asks_the_network_itself in ("iam-role", "container-role"):
                    resolver.remove(asks_the_network_itself)
            found = session.get_credentials()
        except BotoCoreError as error:
            raise self._bad_profile(str(error)) from None
        if found is None:
            raise self._bad_profile("It holds no keys and no sign-in.")
        if wanted.role is not None:
            extra = {"RoleSessionName": SESSION_NAME}
            if wanted.external_id:
                extra["ExternalId"] = wanted.external_id
            fetcher = credentials.AssumeRoleCredentialFetcher(
                client_creator=partial(session.create_client, region_name=wanted.region),
                source_credentials=found,
                role_arn=wanted.role,
                extra_args=extra,
            )
            role: Credentials = credentials.DeferredRefreshableCredentials(
                refresh_using=fetcher.fetch_credentials, method="assume-role"
            )
            # `set_credentials` only takes keys, and these renew themselves.
            session._credentials = role
        self._session = session
        return session

    def _bad_profile(self, why: str) -> PlaceError:
        return PlaceError(
            f"The profile “{self._settings.profile}” of the AWS command line cannot be used. "
            f"{self._security.secrets.mask(why)[:300]}",
            next_step="Sign in with the AWS command line, or choose another profile.",
        )

    # --- requests ---

    def _send(self, request: Any, event_name: str, **_: Any) -> Any:
        """botocore asks for this before each request, and then sends nothing itself."""
        from botocore import exceptions  # egress: names of errors
        from botocore.awsrequest import AWSResponse  # egress: only holds an answer

        is_question = event_name.split(".")[1] in QUESTIONS
        http = self._asking if is_question else self._http
        headers = {
            name: value.decode("latin-1") if isinstance(value, bytes) else str(value)
            for name, value in request.headers.items()
        }
        ours = http.build_request(
            request.method, request.url, content=request.body, headers=headers
        )
        try:
            answer = http.send(ours, stream=True)
        except httpx.TimeoutException:
            raise exceptions.ReadTimeoutError(endpoint_url=request.url) from None
        except httpx.TransportError:
            # Only these are tried again.
            raise exceptions.EndpointConnectionError(endpoint_url=request.url) from None
        return AWSResponse(request.url, answer.status_code, dict(answer.headers), _Raw(answer))


def addresses(settings: AwsSettings, kind: PlaceKind) -> tuple[tuple[str, ...], str]:
    """The computers of Amazon that this account needs: those for the work, and the one for
    questions. The list of botocore says where a service answers. Nothing is asked for it."""
    from botocore.exceptions import BotoCoreError  # egress: the name of an error
    from botocore.session import Session  # egress: used for its lists only

    session = Session()
    session.set_credentials("-", "-")

    def where(service: str, region: str = settings.region) -> str:
        client = session.create_client(service, region_name=region, config=_config())
        return str(client.meta.endpoint_url)

    work, questions = SERVICES[kind]
    found = [where("s3"), where(work)]
    if settings.role is not None:
        found.append(where("sts"))
    # What is wrong with a profile, its first use says.
    with suppress(BotoCoreError):
        for part in _profiles(settings.profile):
            if "role_arn" in part:
                found.append(where("sts"))
            if "sso_region" in part:
                found += [where(service, part["sso_region"]) for service in ("sso", "sso-oidc")]
    return tuple(dict.fromkeys(found)), where(questions)


def _config() -> Any:
    from botocore.config import Config  # egress: only holds settings

    return Config(
        s3={"addressing_style": "path", "us_east_1_regional_endpoint": "regional"},
        retries={"mode": "standard", "total_max_attempts": 4},
        ignore_configured_endpoint_urls=True,
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
    )


def _profiles(name: str | None) -> list[Mapping[str, str]]:
    """The profile, and those that it builds on. The files belong to the user."""
    from botocore.session import Session  # egress: only reads the files of the command line

    if name is None:
        return []
    everything = Session().full_config
    profiles, sessions = everything.get("profiles", {}), everything.get("sso_sessions", {})
    found: list[Mapping[str, str]] = []
    passed: set[str | None] = set()
    next_one: str | None = name
    while next_one in profiles and next_one not in passed:
        passed.add(next_one)
        profile = profiles[next_one]
        found.append({**sessions.get(profile.get("sso_session"), {}), **profile})
        next_one = profile.get("source_profile")
    return found


class _Raw:
    """The content of an answer, as botocore wants it."""

    def __init__(self, answer: httpx.Response) -> None:
        self._answer = answer
        self._blocks = answer.iter_raw()
        self._rest = b""

    def stream(self, *_: Any, **__: Any) -> Iterator[bytes]:
        try:
            yield from self._blocks
        finally:
            self._answer.close()

    def read(self, amount: int | None = None) -> bytes:
        """At most so many bytes, or everything. Nothing at the end."""
        while amount is None or len(self._rest) < amount:
            block = next(self._blocks, None)
            if block is None:
                break
            self._rest += block
        found, self._rest = (
            self._rest[:amount],
            self._rest[len(self._rest) if amount is None else amount :],
        )
        return found

    def close(self) -> None:
        self._answer.close()


def explained(error: Exception, service: str, what: str) -> ServingError:
    """What Amazon says, for people. `what` is the thing it was about, such as "The bucket"."""
    from botocore import exceptions  # egress: names of errors

    if isinstance(error, ServingError):
        return error
    if isinstance(error, exceptions.ClientError):
        found = _refused(error, service, what)
        if isinstance(found, PlaceError):
            found.code_there = str(error.response.get("Error", {}).get("Code", ""))
        return found
    away = (httpx.TransportError, exceptions.HTTPClientError, exceptions.ConnectionError)
    if isinstance(error, away):
        return PlaceUnreachableError("Amazon does not answer.")
    if isinstance(error, exceptions.BotoCoreError):
        name = type(error).__name__
        if "SSO" in name or "Token" in name or "Credential" in name:
            return PlaceError(
                "The sign-in at Amazon is over.",
                next_step="Sign in again with the AWS command line (“aws sso login”), or enter keys.",
            )
        return PlaceError(f"{what} could not be asked ({name}).")
    raise error


def _refused(error: Any, service: str, what: str) -> ServingError:
    details: Mapping[str, Any] = error.response.get("Error", {})
    code, text = str(details.get("Code", "")), " ".join(str(details.get("Message", "")).split())
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if code in _BAD_KEYS:
        return PlaceError(
            _BAD_KEYS[code],
            next_step="Open the place, choose Change, and enter the keys again."
            if "clock" not in _BAD_KEYS[code]
            else "Set the clock of this computer, then try again.",
        )
    if _NO_RIGHTS.search(code):
        return no_rights(
            permission_in(text) or permission_for(service, error.operation_name), what, text
        )
    if code in {"NoSuchBucket"}:
        return RefusedThereError(
            f"{what} does not exist.", next_step="Choose a bucket that is there."
        )
    if status in (301, 307) or code in {"PermanentRedirect", "AuthorizationHeaderMalformed"}:
        return RefusedThereError(
            f"{what} is in another region.",
            next_step="Choose a bucket in the region of the place.",
        )
    if code in {"ServiceQuotaExceededException", "ResourceLimitExceeded", "LimitExceededException"}:
        return RefusedThereError(
            f"The account has reached a limit at Amazon: {text[:300]}",
            next_step="Ask the administrator of the account for a higher quota.",
        )
    if "Throttl" in code or code in {"SlowDown", "TooManyRequestsException"}:
        return PlaceUnreachableError(
            "Amazon has too many requests now.", next_step="Wait, then try again."
        )
    if status is not None and status >= 500:
        return PlaceUnreachableError(f"Amazon has a problem of its own ({code or status}).")
    return RefusedThereError(f"Amazon does not accept this. {what}: {text[:400] or code}")


def permission_in(text: str) -> str | None:
    """Amazon names it in most answers: "… is not authorized to perform: s3:PutObject on …"."""
    found = _PERMISSION.search(text)
    return found.group(1) if found else None


def permission_for(service: str, call: str) -> str:
    """For an answer without a text, such as every one to HEAD."""
    name = f"{service.removesuffix('-runtime')}:{call}"
    return OTHER_NAMES.get(name, name)


def no_rights(permission: str, what: str, text: str = "") -> PlaceRightsError:
    where = f" It says: {text[:300]}" if text else ""
    return PlaceRightsError(
        f"{what}: the account lacks the permission “{permission}”.{where}",
        permission=permission,
        next_step="Ask the administrator of the AWS account to add this permission, then try again.",
    )


def as_json(data: Mapping[str, Any]) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode()


def is_gone(error: PlaceError) -> bool:
    return error.code_there in {"ResourceNotFoundException", "404"}


def missing(*tries: Callable[[], object]) -> list[str]:
    """The permission that each of these calls lacks."""
    found: list[str] = []
    for one in tries:
        try:
            one()
        except PlaceRightsError as error:
            found.append(error.permission or error.detail)
    return list(dict.fromkeys(found))


def attempt(
    work: Callable[[], object], is_gone: Callable[[PlaceError], bool] = is_gone
) -> str | None:
    """Do it, or return why it did not work. That it is gone already is fine."""
    try:
        work()
    except PlaceUnreachableError:
        raise
    except PlaceError as error:
        return None if is_gone(error) else error.detail
    return None

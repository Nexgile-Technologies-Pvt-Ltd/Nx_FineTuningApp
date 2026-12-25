"""Tokens for the services of Google.

There are two ways. A service account signs in with its key, so a schedule works without a
person. Or a user signs in with their own account, and the app sees what that user may see. The
company makes the account or the client in its own Google Cloud project in both cases. See
``guides/google_drive.md``.

One POST to one address is all it takes, so there is no library in between:
https://developers.google.com/identity/protocols/oauth2/service-account and
https://developers.google.com/identity/protocols/oauth2/native-app
"""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from nx_engine.contracts.security import (
    EgressPurpose,
    EgressRefusedError,
    SecretNeedsEntryError,
    SecretNotFoundError,
    Security,
)
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.connectors.web import refused

TOKEN_HOST = "oauth2.googleapis.com"
_TOKEN_URL = f"https://{TOKEN_HOST}/token"
_TIMEOUT_SECONDS = 30.0
_KEY_IS_GOOD_FOR_SECONDS = 3600
_RENEW_BEFORE_SECONDS = 120
#: Google says “slow down” with these, and with the status 403 or 429. See
#: https://developers.google.com/workspace/drive/api/guides/handle-errors
_BUSY = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "sharingRateLimitExceeded"})


@dataclass(frozen=True, slots=True)
class GoogleApp:
    """An OAuth client for programs on a computer, and what it is for."""

    client_id: str
    scopes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ServiceAccount:
    """What the key file of a service account says."""

    email: str
    key_id: str
    private_key: rsa.RSAPrivateKey
    project: str | None

    @classmethod
    def read(cls, text: str) -> ServiceAccount:
        try:
            found = json.loads(text)
            key = serialization.load_pem_private_key(found["private_key"].encode(), None)
            if found["type"] != "service_account" or not isinstance(key, rsa.RSAPrivateKey):
                raise ValueError("another kind of key")
            return cls(
                str(found["client_email"]),
                str(found.get("private_key_id") or ""),
                key,
                found.get("project_id") or None,
            )
        except (ValueError, KeyError, TypeError, AttributeError, UnsupportedAlgorithm):
            # The error can hold a part of the key.
            raise ConnectionProblemError(
                "This is not the key file of a service account.",
                "Open the .json file that Google Cloud gave you, copy all of its text, and enter "
                "it under Change.",
                code="keys_not_valid",
            ) from None


class GoogleTokens:
    """Gives a token that is still good, and gets another one in time."""

    def __init__(self, security: Security, scopes: tuple[str, ...], question: Question) -> None:
        self._http = TokenService(security)
        self._scopes = scopes
        self._question = question
        self._lock = threading.Lock()
        self._token = ""
        self._good_until = 0.0

    def token(self, *, renew: bool = False) -> str:
        with self._lock:
            if renew or time.monotonic() > self._good_until:
                answer = self._http.ask(self._question(self._scopes))
                self._token = str(answer["access_token"])
                seconds = float(answer.get("expires_in") or 0) - _RENEW_BEFORE_SECONDS
                self._good_until = time.monotonic() + seconds
            return self._token

    def close(self) -> None:
        self._http.close()


type Question = Callable[[tuple[str, ...]], Mapping[str, str]]
"""Gets the scopes, and makes the form that asks Google for a token."""


def ask_with_key(security: Security, secret_name: str) -> Question:
    def question(scopes: tuple[str, ...]) -> Mapping[str, str]:
        account = service_account(security, secret_name)
        now = int(time.time())
        claims = {
            "iss": account.email,
            "scope": " ".join(scopes),
            "aud": _TOKEN_URL,
            "iat": now,
            "exp": now + _KEY_IS_GOOD_FOR_SECONDS,
        }
        head = {"alg": "RS256", "typ": "JWT", "kid": account.key_id}
        signed = f"{_part(head)}.{_part(claims)}"
        signature = account.private_key.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256())
        return {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": f"{signed}.{_base64(signature)}",
        }

    return question


def ask_with_sign_in(
    security: Security, app: GoogleApp, *, sign_in: str, client_secret: str
) -> Question:
    def question(_: tuple[str, ...]) -> Mapping[str, str]:
        kept = kept_sign_in(security, sign_in)
        if kept is None:
            raise ConnectionProblemError(
                "Nobody is signed in to Google for this source.",
                "Open this source and sign in with Google.",
                code="sign_in_needed",
            )
        return {
            "grant_type": "refresh_token",
            "refresh_token": str(kept["refresh_token"]),
            "client_id": app.client_id,
            "client_secret": read_secret(security, client_secret, "client secret"),
        }

    return question


def kept_sign_in(security: Security, sign_in: str) -> dict[str, Any] | None:
    """What the store holds after a person signed in: ``refresh_token`` and ``account``."""
    try:
        return dict(json.loads(security.secrets.get(sign_in).reveal()))
    except (SecretNotFoundError, SecretNeedsEntryError, ValueError):
        return None


def service_account(security: Security, secret_name: str) -> ServiceAccount:
    return ServiceAccount.read(read_secret(security, secret_name, "key file"))


def read_secret(security: Security, name: str, label: str) -> str:
    try:
        return security.secrets.get(name).reveal().strip()
    except (SecretNotFoundError, SecretNeedsEntryError):
        raise ConnectionProblemError(
            f"The {label} of this source is not on this computer.",
            f"Open this source, choose Change, and enter the {label}.",
            code="secret_needed",
        ) from None


class TokenService:
    """The one address where Google gives out tokens."""

    def __init__(self, security: Security) -> None:
        self._security = security
        self._http = security.egress.client(EgressPurpose.SOURCE_SYNC, timeout=_TIMEOUT_SECONDS)

    def ask(self, form: Mapping[str, str]) -> dict[str, Any]:
        try:
            response = self._http.post(_TOKEN_URL, data=dict(form))
        except EgressRefusedError as error:
            raise refused(error) from None
        except httpx.TransportError as error:
            raise ConnectionProblemError(
                "The sign-in service of Google does not answer.",
                "Check your connection, then try again.",
                code="no_answer",
            ) from error
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            answer = {}
        if response.is_success and answer.get("access_token"):
            return answer
        raise explain(answer, self._security)

    def close(self) -> None:
        self._http.close()


def explain(answer: Mapping[str, Any], security: Security) -> ConnectionProblemError:
    """Why there is no token. Google says it in one word and a sentence."""
    code = str(answer.get("error") or "")
    text = str(answer.get("error_description") or "")
    said = security.secrets.mask(text)[:300]
    if code == "invalid_grant" and "timeframe" in text:
        return ConnectionProblemError(
            "Google did not accept the time in the sign-in.",
            "Check the clock of this computer, then try again.",
            code="not_allowed",
        )
    if code == "invalid_grant" and ("JWT" in text or "account not found" in text):
        return ConnectionProblemError(
            "Google does not accept the key of this service account. Somebody may have "
            "deleted or disabled the key or the account.",
            "Ask your administrator for a new key file, and enter it under Change.",
            code="keys_not_valid",
        )
    if code == "invalid_grant":
        return ConnectionProblemError(
            "The sign-in to Google is over.",
            "Open this source and sign in with Google.",
            code="sign_in_needed",
        )
    if code in {"invalid_client", "unauthorized_client", "deleted_client"}:
        return ConnectionProblemError(
            "Google does not accept the client ID or the client secret of this source.",
            "Compare both with the page of the client in Google Cloud. The type of the client "
            "has to be “Desktop app”.",
            code="app_not_found",
        )
    if code in {"access_denied", "admin_policy_enforced", "org_internal"}:
        return ConnectionProblemError(
            "Nobody allowed the app to read on the page of Google.",
            "Sign in again and allow it. If your company blocks the app there, ask your "
            "administrator to allow the client in the Google Admin console, under Security, API "
            "controls.",
            code="not_allowed",
        )
    return ConnectionProblemError(
        f"Google did not let the app sign in{f' ({code})' if code else ''}. It says: "
        f"{said or 'nothing more'}",
        "Show this message to your administrator.",
        code="not_allowed",
    )


@dataclass(frozen=True, slots=True)
class GoogleError:
    """Why a service of Google said no."""

    status: int
    reason: str
    """One word, such as ``notFound``."""
    message: str

    @property
    def is_switched_off(self) -> bool:
        return self.reason in {"accessNotConfigured", "SERVICE_DISABLED"}


def error_of(response: httpx.Response) -> GoogleError:
    try:
        found = response.json()["error"]
        first = (found.get("errors") or [{}])[0]
        detail: Mapping[str, Any] = next(
            (it for it in found.get("details") or () if it.get("reason")), {}
        )
        reason = str(first.get("reason") or detail.get("reason") or found.get("status") or "")
        if detail.get("reason") == "SERVICE_DISABLED":
            reason = "SERVICE_DISABLED"
        return GoogleError(response.status_code, reason, str(found.get("message") or "")[:300])
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return GoogleError(response.status_code, "", "")


def is_busy(response: httpx.Response) -> bool:
    return error_of(response).reason in _BUSY


def switched_off(name: str) -> ConnectionProblemError:
    return ConnectionProblemError(
        f"The {name} is switched off in the Google Cloud project of this sign-in.",
        f"Ask your administrator to enable the {name} there. It can take some minutes until it "
        "works. The guide of this source says how.",
        code="not_allowed",
    )


def _part(values: Mapping[str, Any]) -> str:
    return _base64(json.dumps(values, separators=(",", ":")).encode())


def _base64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

"""Sign in with OpenID Connect: the authorization code flow with PKCE.

What is checked follows OpenID Connect Core 1.0, section 3.1.3.7, and RFC 9700. PyJWT checks the
signature and the times. Where the sources are: docs/decisions/E20.6.md.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from nx_engine.contracts.security import EgressRefusedError
from nx_engine.modules.security.identity.provider import (
    CLOCK_TOLERANCE,
    Answer,
    Certificate,
    Refusal,
    SignInRefusedError,
    Start,
    clean_groups,
    clean_name,
    wrong,
)

ALGORITHMS = (
    "RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA",
)  # fmt: skip
"""Only those with a public key. With HS256, whoever knows the client secret could sign."""
KEEP_DESCRIPTION = 3600.0
KEEP_KEYS = 3600.0
ASK_AGAIN = 60.0
"""A new key is looked up at once, but a made-up one cannot make us ask all the time."""
LARGEST_ANSWER = 1_000_000
SCOPES = "openid profile email"

type Http = Callable[[], AbstractContextManager[httpx.Client]]


@dataclass(frozen=True, slots=True, kw_only=True)
class OidcSettings:
    issuer: str
    """The address of the provider, exactly as it writes it in its answers."""
    client_id: str
    scopes: str = SCOPES
    groups_claim: str = "groups"
    subject_claim: str = "sub"
    internal: bool = False
    """The provider is in the company's own network."""


@dataclass(frozen=True, slots=True)
class Description:
    """What the provider says about itself under `/.well-known/openid-configuration`."""

    authorize: str
    token: str
    keys: str
    names_itself: bool
    secret_in_header: bool

    @property
    def places(self) -> tuple[str, ...]:
        """The addresses that this server connects to. The browser opens `authorize`."""
        return self.token, self.keys


class Oidc:
    """Implements `Provider`. Keep one for each provider, because it remembers the keys."""

    def __init__(
        self,
        settings: OidcSettings,
        *,
        redirect_uri: str,
        http: Http,
        client_secret: Callable[[], str | None],
    ) -> None:
        self._settings = settings
        self._redirect_uri = redirect_uri
        self._http = http
        self._client_secret = client_secret
        self._lock = threading.Lock()
        self._description: tuple[float, Description] | None = None
        self._keys: tuple[float, Mapping[str, Mapping[str, Any]]] | None = None

    def certificates(self) -> Sequence[Certificate]:
        return ()

    def start(self, state: str, now: datetime) -> Start:
        nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        question = {
            "response_type": "code",
            "client_id": self._settings.client_id,
            "redirect_uri": self._redirect_uri,
            "scope": self._settings.scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge_of(verifier),
            "code_challenge_method": "S256",
        }
        place = self.describe().authorize
        sign = "&" if urlsplit(place).query else "?"
        return Start(f"{place}{sign}{urlencode(question)}", {"nonce": nonce, "verifier": verifier})

    def finish(self, form: Mapping[str, str], asked: Mapping[str, str], now: datetime) -> Answer:
        described = self.describe()
        named = form.get("iss")
        if (named or described.names_itself) and named != self._settings.issuer:
            raise wrong("The answer comes from another login service.")
        if "error" in form:
            raise SignInRefusedError(
                Refusal.PROVIDER_REFUSED,
                f"The login service did not sign you in ({clean_name(form['error'], '?')[:80]}).",
            )
        code = form.get("code")
        if not code:
            raise wrong("The answer of the login service is not complete.")
        token = self._fetch_token(described, code, asked["verifier"])
        return self._read(self._claims(token, asked["nonce"]))

    # -- the provider ------------------------------------------------------------ #

    def describe(self) -> Description:
        with self._lock:
            if self._description and time.monotonic() - self._description[0] < KEEP_DESCRIPTION:
                return self._description[1]
        issuer = self._settings.issuer
        found = self._get(f"{issuer.rstrip('/')}/.well-known/openid-configuration")
        if found.get("issuer") != issuer:
            raise SignInRefusedError(
                Refusal.NOT_SUPPORTED,
                f"The login service calls itself “{clean_name(str(found.get('issuer')), '?')}”, "
                f"and not “{issuer}”.",
                next_step="Enter the address exactly as the login service writes it.",
            )
        places = [found.get(it) for it in ("authorization_endpoint", "token_endpoint", "jwks_uri")]
        if not all(isinstance(it, str) and it.startswith("https://") for it in places):
            raise SignInRefusedError(
                Refusal.NOT_SUPPORTED, "The login service does not name encrypted addresses."
            )
        methods = found.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])
        authorize, token, keys = map(str, places)
        described = Description(
            authorize,
            token,
            keys,
            names_itself=found.get("authorization_response_iss_parameter_supported") is True,
            secret_in_header="client_secret_basic" in methods,
        )
        with self._lock:
            self._description = time.monotonic(), described
        return described

    def _get(self, url: str) -> dict[str, Any]:
        with self._http() as http:
            return _answer_of(http, "GET", url)

    def _fetch_token(self, described: Description, code: str, verifier: str) -> str:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._redirect_uri,
            "code_verifier": verifier,
        }
        client_id, secret = self._settings.client_id, self._client_secret()
        headers = {}
        if secret and described.secret_in_header:
            # RFC 6749, section 2.3.1: both are encoded like a form first.
            both = ":".join(urlencode({"": it})[1:] for it in (client_id, secret))
            headers["authorization"] = f"Basic {base64.b64encode(both.encode()).decode()}"
        else:
            form["client_id"] = client_id
            if secret:
                form["client_secret"] = secret
        with self._http() as http:
            found = _answer_of(http, "POST", described.token, data=form, headers=headers)
        token = found.get("id_token")
        if not isinstance(token, str):
            raise wrong("The login service did not say who you are.")
        return token

    def _key(self, name: str) -> Mapping[str, Any]:
        with self._lock:
            kept = self._keys
        age = time.monotonic() - kept[0] if kept else KEEP_KEYS
        if kept is None or age >= (KEEP_KEYS if name in kept[1] else ASK_AGAIN):
            found = self._get(self.describe().keys).get("keys", [])
            by_name = {str(it.get("kid", "")): it for it in found if isinstance(it, dict)}
            kept = time.monotonic(), by_name
            with self._lock:
                self._keys = kept
        try:
            return kept[1][name]
        except KeyError:
            raise wrong(
                "The answer is signed with a key that the login service does not name."
            ) from None

    def _claims(self, token: str, nonce: str) -> dict[str, Any]:
        import jwt  # only the team server has it

        settings = self._settings
        try:
            header = jwt.get_unverified_header(token)
            algorithm = header.get("alg")
            if algorithm not in ALGORITHMS:
                raise wrong("The answer is not signed in a way that this app accepts.")
            key = jwt.PyJWK(dict(self._key(str(header.get("kid", "")))), algorithm)
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[algorithm],
                audience=settings.client_id,
                issuer=settings.issuer,
                leeway=CLOCK_TOLERANCE,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
            )
        except (jwt.ExpiredSignatureError, jwt.ImmatureSignatureError) as error:
            raise SignInRefusedError(
                Refusal.TOO_LATE,
                "The answer of the login service is not valid at this time. Its clock and the "
                "clock of this server may differ.",
            ) from error
        except jwt.PyJWTError as error:
            raise wrong(
                "The answer is not from the login service, or somebody changed it."
            ) from error
        if not secrets.compare_digest(str(claims["nonce"]).encode(), nonce.encode()):
            raise wrong("The answer belongs to another sign-in.")
        audience = claims["aud"]
        presenter = claims.get("azp", settings.client_id)
        if presenter != settings.client_id or (
            isinstance(audience, list) and len(audience) > 1 and "azp" not in claims
        ):
            raise wrong("The answer is meant for another app.")
        return claims

    def _read(self, claims: Mapping[str, Any]) -> Answer:
        subject = claims.get(self._settings.subject_claim)
        if not isinstance(subject, str) or not subject:
            raise SignInRefusedError(
                Refusal.NOT_SUPPORTED,
                f"The login service does not send “{self._settings.subject_claim}”.",
            )
        email = claims.get("email")
        email = clean_name(email, "") or None if isinstance(email, str) else None
        name = claims.get("name") or claims.get("preferred_username")
        return Answer(
            subject=subject,
            name=clean_name(name if isinstance(name, str) else None, email or subject),
            email=email,
            groups=self._groups(claims),
            how=_how(claims),
        )

    def _groups(self, claims: Mapping[str, Any]) -> list[str]:
        claim = self._settings.groups_claim
        # Entra ID leaves the groups out when there are more than 200, and names a place to ask.
        if claim in (claims.get("_claim_names") or ()):
            raise SignInRefusedError(
                Refusal.TOO_MANY_GROUPS, "You are in more groups than the login service can send."
            )
        found = claims.get(claim, [])
        found = [found] if isinstance(found, str) else found
        return clean_groups([it for it in found if isinstance(it, str)])


def challenge_of(verifier: str) -> str:
    """PKCE, S256 (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _how(claims: Mapping[str, Any]) -> str | None:
    """`amr` says with what, such as `pwd` and `mfa` (RFC 8176), and `acr` how strong it was."""
    methods = claims.get("amr")
    if isinstance(methods, list) and methods:
        return clean_name(" ".join(str(it) for it in methods), "")[:100] or None
    strength = claims.get("acr")
    return clean_name(str(strength), "")[:100] or None if strength else None


def _answer_of(http: httpx.Client, method: str, url: str, **options: Any) -> dict[str, Any]:
    try:
        with http.stream(method, url, **options) as answer:
            body = b""
            for part in answer.iter_bytes():
                body += part
                if len(body) > LARGEST_ANSWER:
                    raise wrong("The answer of the login service is too long.")
            status = answer.status_code
    except EgressRefusedError:
        raise
    except httpx.HTTPError as error:
        raise SignInRefusedError(
            Refusal.PROVIDER_DOWN, "Your company's login service does not answer."
        ) from error
    if status >= 500 or status == 429:
        raise SignInRefusedError(
            Refusal.PROVIDER_DOWN, f"Your company's login service has a problem (error {status})."
        )
    try:
        found = json.loads(body)
    except ValueError:
        found = None
    if status != 200 or not isinstance(found, dict):
        why = found.get("error") if isinstance(found, dict) else None
        raise SignInRefusedError(
            Refusal.PROVIDER_REFUSED,
            f"The login service refused the request ({clean_name(str(why or status), '?')[:80]}).",
        )
    return found

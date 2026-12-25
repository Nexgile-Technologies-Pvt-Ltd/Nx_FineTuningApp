"""Tokens for Microsoft Graph, with MSAL, the library that Microsoft makes for this.

There are two ways. An app registration signs in as itself with a client secret, so a schedule
works without a person. Or a user signs in with their own account, and the app sees what that
user may see. The company registers the app in both cases, and decides what it may read. See
``guides/sharepoint.md``.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Generator, Mapping
from typing import TYPE_CHECKING, Any, cast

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
    import msal  # type: ignore[import-untyped]

LOGIN_HOST = "login.microsoftonline.com"
GRAPH_HOST = "graph.microsoft.com"
#: Everything that the administrator has allowed for this app, and nothing by name.
SCOPES = (f"https://{GRAPH_HOST}/.default",)

GUIDE = "The guide for your administrator is in the app, under “Change” of this source."
_TIMEOUT_SECONDS = 30.0
_CODE = re.compile(r"AADSTS(\d+)")


class SignInNeededError(ConnectionProblemError):
    """Nobody is signed in, or the sign-in is over. Only a person can repair it."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message, "Open this source and sign in with Microsoft.", code="sign_in_needed"
        )


class Tokens:
    """Gives a token that is still good. MSAL keeps it, and renews it in time."""

    def __init__(
        self,
        security: Security,
        *,
        tenant: str,
        client_id: str,
        secret_name: str | None,
        cache_name: str | None,
    ) -> None:
        """Either ``secret_name``, for the app itself, or ``cache_name``, for a user."""
        self._security = security
        self._tenant = tenant
        self._client_id = client_id
        self._secret_name = secret_name
        self._cache_name = cache_name
        self._http = MsalHttp(security)
        self._app: msal.ClientApplication | None = None
        self._lock = threading.Lock()

    def token(self, *, renew: bool = False) -> str:
        """``renew`` asks for another one, because the service refused the last."""
        with self._lock:
            try:
                answer = self._for_app(renew) if self._secret_name else self._for_user(renew)
            except EgressRefusedError as error:
                raise refused(error) from None
            except httpx.TransportError as error:
                raise ConnectionProblemError(
                    "The sign-in service of Microsoft does not answer.",
                    "Check your connection, then try again.",
                    code="no_answer",
                ) from error
            except ValueError as error:
                # MSAL looks the company up first, and says it this way when there is none.
                raise unknown_company(self._tenant) from error
        if "access_token" not in answer:
            raise explain(answer, self._client_id, self._security)
        return str(answer["access_token"])

    def close(self) -> None:
        self._http.close()

    def _for_app(self, renew: bool) -> Mapping[str, Any]:
        import msal

        if self._app is None:
            assert self._secret_name is not None
            try:
                secret = self._security.secrets.get(self._secret_name).reveal()
            except (SecretNotFoundError, SecretNeedsEntryError):
                raise ConnectionProblemError(
                    "The client secret of this source is not on this computer.",
                    "Open this source, choose Change, and enter the client secret.",
                    code="secret_needed",
                ) from None
            self._app = msal.ConfidentialClientApplication(
                self._client_id, secret, authority(self._tenant), http_client=self._http
            )
        app = cast("msal.ConfidentialClientApplication", self._app)
        if renew:
            app.remove_tokens_for_client()
        return dict(app.acquire_token_for_client(list(SCOPES)) or {})

    def _for_user(self, renew: bool) -> Mapping[str, Any]:
        import msal

        assert self._cache_name is not None
        if self._app is None:
            cache = open_cache(self._security, self._cache_name)
            self._app = msal.PublicClientApplication(
                self._client_id,
                authority=authority(self._tenant),
                token_cache=cache,
                http_client=self._http,
            )
        accounts = self._app.get_accounts()
        if not accounts:
            raise SignInNeededError("Nobody is signed in to Microsoft for this source.")
        answer = self._app.acquire_token_silent_with_error(
            list(SCOPES), accounts[0], force_refresh=renew
        )
        keep_cache(self._security, self._cache_name, self._app.token_cache)
        if answer is None:
            raise SignInNeededError("The sign-in to Microsoft is over.")
        return dict(answer)


class BearerAuth(httpx.Auth):
    """Puts the token on requests to Graph, and only there."""

    def __init__(self, tokens: Tokens) -> None:
        self._tokens = tokens

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        if request.url.host != GRAPH_HOST or request.url.scheme != "https":
            raise ConnectionProblemError(
                "Microsoft Graph sent the app to an address that is not its own.",
                "Check whether a proxy of your network changes the answers.",
                code="answer_not_understood",
            )
        request.headers["Authorization"] = f"Bearer {self._tokens.token()}"
        response = yield request
        if response.status_code == httpx.codes.UNAUTHORIZED:
            request.headers["Authorization"] = f"Bearer {self._tokens.token(renew=True)}"
            yield request


class MsalHttp:
    """The two calls that MSAL needs, through the network guard."""

    def __init__(self, security: Security) -> None:
        self._http = security.egress.client(EgressPurpose.SOURCE_SYNC, timeout=_TIMEOUT_SECONDS)

    def get(self, url: str, params: Any = None, headers: Any = None, **_: Any) -> httpx.Response:
        return self._http.get(url, params=params, headers=headers)

    def post(
        self, url: str, params: Any = None, data: Any = None, headers: Any = None, **_: Any
    ) -> httpx.Response:
        if isinstance(data, str | bytes):
            return self._http.post(url, params=params, content=data, headers=headers)
        return self._http.post(url, params=params, data=data, headers=headers)

    def close(self) -> None:
        self._http.close()


def authority(tenant: str) -> str:
    return f"https://{LOGIN_HOST}/{tenant}"


def open_cache(security: Security, name: str) -> msal.SerializableTokenCache:
    import msal  # type: ignore[import-untyped]

    cache = msal.SerializableTokenCache()
    try:
        cache.deserialize(security.secrets.get(name).reveal())
    except (SecretNotFoundError, SecretNeedsEntryError):
        pass
    except ValueError:
        cache.deserialize(None)
    return cache


def keep_cache(security: Security, name: str, cache: Any) -> None:
    if not cache.has_state_changed:
        return
    known = {secret.name: secret for secret in security.secrets.list()}
    there = known.get(name)
    security.secrets.put(
        name,
        cache.serialize(),
        label=there.label if there else None,
        screen_path=there.screen_path if there else None,
        session_only=there is not None and there.state == "session_only",
    )


def explain(
    answer: Mapping[str, Any], client_id: str, security: Security
) -> ConnectionProblemError:
    """Microsoft says what is wrong with a number. The numbers are explained at
    https://learn.microsoft.com/entra/identity-platform/reference-error-codes"""
    text = str(answer.get("error_description") or answer.get("error") or "")
    found = _CODE.search(text)
    code = found.group(1) if found else ""
    if code in {"65001", "90094"}:
        return not_allowed(client_id)
    if code in {"7000215", "7000222"}:
        state = "is not valid" if code == "7000215" else "has expired"
        return ConnectionProblemError(
            f"The client secret of this source {state}.",
            "Ask your administrator for a new secret of the app registration. Enter its value, "
            "not its ID, under Change.",
            code="secret_needed",
        )
    if code == "700016":
        return ConnectionProblemError(
            f"Your company has no app registration with the client ID {client_id}.",
            "Check the client ID and the tenant ID on the overview page of the app registration.",
            code="app_not_found",
        )
    if code == "90002":
        return unknown_company("")
    if code == "50105":
        return ConnectionProblemError(
            "Your account may not use this app registration.",
            "Ask your administrator to assign you to the app in Microsoft Entra, under "
            "Enterprise applications, Users and groups.",
            code="not_allowed",
        )
    if code == "53003":
        return ConnectionProblemError(
            "A rule of your company (Conditional Access) blocks this sign-in.",
            f"Ask your administrator to allow the app with the client ID {client_id} on this "
            "computer.",
            code="not_allowed",
        )
    if code == "7000218":
        return ConnectionProblemError(
            "The app registration does not allow a user to sign in from this app.",
            "Ask your administrator to add the platform “Mobile and desktop applications” with "
            f"the address http://localhost to the app registration. {GUIDE}",
            code="not_allowed",
        )
    if answer.get("error") in {"interaction_required", "invalid_grant", "login_required"}:
        return SignInNeededError("Microsoft asks for a new sign-in.")
    number = f" (AADSTS{code})" if code else ""
    first = security.secrets.mask(text.partition("\r\n")[0].partition(" Trace ID")[0])[:300]
    return ConnectionProblemError(
        f"Microsoft did not let the app sign in{number}. It says: {first or 'nothing more'}",
        "Show this message to your administrator.",
        code="not_allowed",
    )


def not_allowed(client_id: str, site: str | None = None) -> ConnectionProblemError:
    """Says exactly what to ask for, because the user cannot give it."""
    place = f" {site}" if site else ""
    return ConnectionProblemError(
        f"Your administrator has not allowed the app to read this site{place}.",
        f"Ask for two things for the app registration {client_id}: the Microsoft Graph "
        "permission “Sites.Selected” with admin consent, and the role “read” on the site"
        f"{place}. {GUIDE}",
        code="not_allowed",
    )


def unknown_company(tenant: str) -> ConnectionProblemError:
    named = f" “{tenant}”" if tenant else ""
    return ConnectionProblemError(
        f"Microsoft does not know the company{named}.",
        "Enter the tenant ID from the overview page of the app registration, or a domain such "
        "as contoso.onmicrosoft.com.",
        code="tenant_not_found",
    )

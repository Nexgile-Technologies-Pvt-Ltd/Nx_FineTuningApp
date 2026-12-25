"""How Microsoft signs a person in, with MSAL. This is what it asks of a program on a computer:
https://learn.microsoft.com/entra/identity-platform/v2-oauth2-auth-code-flow
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import httpx

from nx_engine.contracts.security import EgressRefusedError
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.connectors.microsoft import (
    MicrosoftApp,
    MsalHttp,
    authority,
    explain,
    open_cache,
    unknown_company,
)
from nx_engine.modules.sources.connectors.web import refused

if TYPE_CHECKING:
    from nx_engine.contracts.security import Security

DONE_PAGE = (
    "<!doctype html><title>Signed in</title><h1>You are signed in</h1>"
    "<p>Go back to the app. You can close this page.</p>"
)
ERROR_PAGE = (
    "<!doctype html><title>Not signed in</title><h1>You are not signed in</h1>"
    "<p>Go back to the app. It says what happened.</p>"
)


class MicrosoftSignIn:
    service = "Microsoft"

    def __init__(self, security: Security, app: MicrosoftApp) -> None:
        self._security = security
        self._registered = app
        self._http = MsalHttp(security)
        self._app: Any = None
        self._flow: dict[str, Any] = {}
        self._receiver: Any = None

    def start(self) -> str:
        import msal  # type: ignore[import-untyped]
        from msal.oauth2cli.authcode import (  # type: ignore[import-untyped]
            AuthCodeReceiver,
        )

        try:
            self._app = msal.PublicClientApplication(
                self._registered.client_id,
                authority=authority(self._registered.tenant),
                token_cache=msal.SerializableTokenCache(),
                http_client=self._http,
            )
        except EgressRefusedError as error:
            raise refused(error) from None
        except httpx.TransportError as error:
            raise _no_answer() from error
        except ValueError as error:
            raise unknown_company(self._registered.tenant) from error
        self._receiver = AuthCodeReceiver(port=0)
        self._flow = self._app.initiate_auth_code_flow(
            list(self._registered.scopes),
            redirect_uri=f"http://localhost:{self._receiver.get_port()}",
            prompt="select_account",
            response_mode="form_post",
        )
        return str(self._flow["auth_uri"])

    def finish(self, wait_seconds: float) -> tuple[str, str | None] | None:
        answer = self._receiver.get_auth_response(
            timeout=wait_seconds,
            state=self._flow["state"],
            success_template=DONE_PAGE,
            error_template=ERROR_PAGE,
        )
        if not answer:
            return None
        try:
            token = self._app.acquire_token_by_auth_code_flow(self._flow, answer)
        except httpx.TransportError as error:
            raise _no_answer() from error
        except ValueError as error:
            raise ConnectionProblemError(
                "The answer in the browser does not belong to this sign-in.",
                "Start the sign-in again.",
            ) from error
        if "access_token" not in token:
            raise explain(token, self._registered, self._security)
        return self._app.token_cache.serialize(), _name(self._app.get_accounts())

    def close(self) -> None:
        if self._receiver is not None:
            self._receiver.close()
        self._http.close()


def microsoft_account(security: Security, cache_name: str) -> str | None:
    """Who is signed in now."""
    import msal

    cache = open_cache(security, cache_name)
    kind = msal.TokenCache.CredentialType.ACCOUNT
    return next((name for entry in cache.search(kind) if (name := _name([entry]))), None)


def _name(accounts: list[Mapping[str, Any]]) -> str | None:
    return str(accounts[0].get("username") or "your account") if accounts else None


def _no_answer() -> ConnectionProblemError:
    return ConnectionProblemError(
        "The sign-in service of Microsoft does not answer.",
        "Check your connection, then try again.",
        code="no_answer",
    )

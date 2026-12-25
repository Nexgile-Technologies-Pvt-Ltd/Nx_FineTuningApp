"""A person signs in with Microsoft, in their own browser.

The app never sees the password. It opens a door on this computer (``http://localhost``) for a
few minutes. Microsoft sends the browser there with a code, and the code becomes a token that
goes to the secret store. This is what Microsoft asks of a program on a computer:
https://learn.microsoft.com/entra/identity-platform/v2-oauth2-auth-code-flow
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import httpx

from nx_engine.contracts.security import EgressRefusedError, SecurityError
from nx_engine.modules.sources.connect import SIGN_IN, SharePointSettings, secret_name
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.connectors.microsoft import (
    SCOPES,
    MsalHttp,
    authority,
    explain,
    open_cache,
    unknown_company,
)
from nx_engine.modules.sources.connectors.web import refused
from nx_engine.modules.sources.models import SourceRow

if TYPE_CHECKING:
    import msal  # type: ignore[import-untyped]

    from nx_engine.contracts.security import Security

log = logging.getLogger(__name__)

#: So long the app waits for a person to sign in (proposed).
WAIT_SECONDS = 600.0
_DONE_PAGE = (
    "<!doctype html><title>Signed in</title><h1>You are signed in</h1>"
    "<p>Go back to the app. You can close this page.</p>"
)
_ERROR_PAGE = (
    "<!doctype html><title>Not signed in</title><h1>You are not signed in</h1>"
    "<p>Go back to the app. It says what happened.</p>"
)


class SignInState(StrEnum):
    NOT_SIGNED_IN = "not_signed_in"
    WAITING = "waiting"
    """The browser is open, and the app waits for the person."""
    SIGNED_IN = "signed_in"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class SignIn:
    state: SignInState
    account: str | None = None
    """The name of the account, as Microsoft shows it."""
    address: str | None = None
    """Where the browser has to go. Only while the app waits."""
    error: str | None = None
    next_step: str | None = None


class SignIns:
    """The sign-ins that wait now. Only one for each source."""

    def __init__(self, security: Security) -> None:
        self._security = security
        self._attempts: dict[str, _Attempt] = {}
        self._lock = threading.Lock()

    def start(self, source: SourceRow, *, session_only: bool = False) -> SignIn:
        """Opens the door and returns the address for the browser."""
        settings = SharePointSettings.model_validate(source.settings)
        attempt = _Attempt(self._security, source, settings, session_only)
        with self._lock:
            earlier = self._attempts.pop(source.id, None)
            self._attempts[source.id] = attempt
        if earlier is not None:
            earlier.close()
        return attempt.start()

    def state(self, source: SourceRow) -> SignIn:
        attempt = self._attempts.get(source.id)
        if attempt is not None and attempt.now.state is not SignInState.SIGNED_IN:
            return attempt.now
        for entry in _accounts(self._security, source.id):
            return SignIn(SignInState.SIGNED_IN, account=entry)
        return SignIn(SignInState.NOT_SIGNED_IN)

    def close(self) -> None:
        with self._lock:
            attempts = list(self._attempts.values())
            self._attempts.clear()
        for attempt in attempts:
            attempt.close()


class _Attempt:
    def __init__(
        self,
        security: Security,
        source: SourceRow,
        settings: SharePointSettings,
        session_only: bool,
    ) -> None:
        self._security = security
        self._source_id = source.id
        self._source_name = source.name
        self._settings = settings
        self._session_only = session_only
        self._http = MsalHttp(security)
        self._receiver: Any = None
        self.now = SignIn(SignInState.NOT_SIGNED_IN)

    def start(self) -> SignIn:
        import msal
        from msal.oauth2cli.authcode import (  # type: ignore[import-untyped]
            AuthCodeReceiver,
        )

        try:
            app = msal.PublicClientApplication(
                self._settings.client_id,
                authority=authority(self._settings.tenant),
                token_cache=msal.SerializableTokenCache(),
                http_client=self._http,
            )
        except EgressRefusedError as error:
            raise refused(error) from None
        except httpx.TransportError as error:
            raise _no_answer() from error
        except ValueError as error:
            raise unknown_company(self._settings.tenant) from error
        self._receiver = AuthCodeReceiver(port=0)
        flow = app.initiate_auth_code_flow(
            list(SCOPES),
            redirect_uri=f"http://localhost:{self._receiver.get_port()}",
            prompt="select_account",
            response_mode="form_post",
        )
        self.now = SignIn(SignInState.WAITING, address=flow["auth_uri"])
        threading.Thread(
            target=self._wait, args=(app, flow), name="sources-sign-in", daemon=True
        ).start()
        return self.now

    def close(self) -> None:
        if self._receiver is not None:
            self._receiver.close()

    def _wait(self, app: msal.PublicClientApplication, flow: dict[str, Any]) -> None:
        try:
            self.now = self._finish(app, flow)
        except ConnectionProblemError as error:
            self.now = SignIn(SignInState.FAILED, error=error.detail, next_step=error.next_step)
        except SecurityError as error:
            self.now = SignIn(SignInState.FAILED, error=error.detail, next_step=error.next_step)
        except Exception:
            log.exception("A sign-in with Microsoft stopped")
            self.now = SignIn(
                SignInState.FAILED,
                error="The sign-in stopped because of an unexpected error in the app.",
                next_step="Try again.",
            )
        finally:
            self._receiver.close()
            self._http.close()

    def _finish(self, app: msal.PublicClientApplication, flow: dict[str, Any]) -> SignIn:
        answer = self._receiver.get_auth_response(
            timeout=WAIT_SECONDS,
            state=flow["state"],
            success_template=_DONE_PAGE,
            error_template=_ERROR_PAGE,
        )
        if not answer:
            raise ConnectionProblemError(
                "Nobody signed in, so the app stopped waiting.", "Start the sign-in again."
            )
        try:
            token = app.acquire_token_by_auth_code_flow(flow, answer)
        except httpx.TransportError as error:
            raise _no_answer() from error
        except ValueError as error:
            raise ConnectionProblemError(
                "The answer in the browser does not belong to this sign-in.",
                "Start the sign-in again.",
            ) from error
        if "access_token" not in token:
            raise explain(token, self._settings.client_id, self._security)
        self._security.secrets.put(
            secret_name(self._source_id, SIGN_IN),
            app.token_cache.serialize(),
            label=f"Microsoft sign-in of “{self._source_name}”",
            screen_path=f"/sources/connections/{self._source_id}",
            session_only=self._session_only,
        )
        return SignIn(SignInState.SIGNED_IN, account=_account(app.get_accounts()))


def _accounts(security: Security, source_id: str) -> list[str]:
    import msal  # type: ignore[import-untyped]

    cache = open_cache(security, secret_name(source_id, SIGN_IN))
    kind = msal.TokenCache.CredentialType.ACCOUNT
    found = [_account([entry]) for entry in cache.search(kind)]
    return [name for name in found if name]


def _account(accounts: list[Mapping[str, Any]]) -> str | None:
    return str(accounts[0].get("username") or "your account") if accounts else None


def _no_answer() -> ConnectionProblemError:
    return ConnectionProblemError(
        "The sign-in service of Microsoft does not answer.",
        "Check your connection, then try again.",
        code="no_answer",
    )

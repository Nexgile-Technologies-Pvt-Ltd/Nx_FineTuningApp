"""A person signs in with Microsoft or Google, in their own browser.

The app never sees the password. It opens a door on this computer (``http://localhost``) for a
few minutes. The service sends the browser there with a code, and the code becomes a token that
goes to the secret store. How each service wants it is in ``signin_microsoft.py`` and
``signin_google.py``.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from nx_engine.contracts.security import SecurityError
from nx_engine.modules.sources.connect import CLIENT_SECRET, SIGN_IN, browser_app, secret_name
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.connectors.google import GoogleApp
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.signin_google import GoogleSignIn, google_account
from nx_engine.modules.sources.signin_microsoft import MicrosoftSignIn, microsoft_account

if TYPE_CHECKING:
    from nx_engine.contracts.security import Security

log = logging.getLogger(__name__)

#: So long the app waits for a person to sign in (proposed).
WAIT_SECONDS = 600.0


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
    """The name of the account, as the service shows it."""
    address: str | None = None
    """Where the browser has to go. Only while the app waits."""
    error: str | None = None
    next_step: str | None = None


class BrowserSignIn(Protocol):
    """How one service signs a person in."""

    service: str

    def start(self) -> str:
        """Opens the door, and returns the address for the browser."""
        ...

    def finish(self, wait_seconds: float) -> tuple[str, str | None] | None:
        """Waits for the person. Returns the secret to keep and the name of the account, or
        ``None`` when nobody came."""
        ...

    def close(self) -> None: ...


class SignIns:
    """The sign-ins that wait now. Only one for each source."""

    def __init__(self, security: Security) -> None:
        self._security = security
        self._attempts: dict[str, _Attempt] = {}
        self._lock = threading.Lock()

    def start(self, source: SourceRow, *, session_only: bool = False) -> SignIn:
        """Opens the door and returns the address for the browser."""
        attempt = _Attempt(self._security, source, self._way(source), session_only)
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
        find = google_account if _is_google(source) else microsoft_account
        account = find(self._security, secret_name(source.id, SIGN_IN))
        if account is not None:
            return SignIn(SignInState.SIGNED_IN, account=account)
        return SignIn(SignInState.NOT_SIGNED_IN)

    def close(self) -> None:
        with self._lock:
            attempts = list(self._attempts.values())
            self._attempts.clear()
        for attempt in attempts:
            attempt.close()

    def _way(self, source: SourceRow) -> BrowserSignIn:
        app = browser_app(source.kind, source.settings)
        if isinstance(app, GoogleApp):
            return GoogleSignIn(self._security, app, secret_name(source.id, CLIENT_SECRET))
        return MicrosoftSignIn(self._security, app)


class _Attempt:
    def __init__(
        self, security: Security, source: SourceRow, way: BrowserSignIn, session_only: bool
    ) -> None:
        self._security = security
        self._source_id = source.id
        self._source_name = source.name
        self._way = way
        self._session_only = session_only
        self.now = SignIn(SignInState.NOT_SIGNED_IN)

    def start(self) -> SignIn:
        self.now = SignIn(SignInState.WAITING, address=self._way.start())
        threading.Thread(target=self._wait, name="sources-sign-in", daemon=True).start()
        return self.now

    def close(self) -> None:
        self._way.close()

    def _wait(self) -> None:
        try:
            self.now = self._finish()
        except (ConnectionProblemError, SecurityError) as error:
            self.now = SignIn(SignInState.FAILED, error=error.detail, next_step=error.next_step)
        except Exception:
            log.exception("A sign-in with %s stopped", self._way.service)
            self.now = SignIn(
                SignInState.FAILED,
                error="The sign-in stopped because of an unexpected error in the app.",
                next_step="Try again.",
            )
        finally:
            self._way.close()

    def _finish(self) -> SignIn:
        found = self._way.finish(WAIT_SECONDS)
        if found is None:
            raise ConnectionProblemError(
                "Nobody signed in, so the app stopped waiting.", "Start the sign-in again."
            )
        secret, account = found
        self._security.secrets.put(
            secret_name(self._source_id, SIGN_IN),
            secret,
            label=f"{self._way.service} sign-in of “{self._source_name}”",
            screen_path=f"/sources/connections/{self._source_id}",
            session_only=self._session_only,
        )
        return SignIn(SignInState.SIGNED_IN, account=account)


def _is_google(source: SourceRow) -> bool:
    return isinstance(browser_app(source.kind, source.settings), GoogleApp)

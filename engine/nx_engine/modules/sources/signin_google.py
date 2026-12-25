"""How Google signs a person in. This is what it asks of a program on a computer:
https://developers.google.com/identity/protocols/oauth2/native-app
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit

from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.connectors.google import (
    GoogleApp,
    TokenService,
    explain,
    kept_sign_in,
    read_secret,
)
from nx_engine.modules.sources.signin_microsoft import DONE_PAGE, ERROR_PAGE

if TYPE_CHECKING:
    from nx_engine.contracts.security import Security

_PAGE = "https://accounts.google.com/o/oauth2/v2/auth"
_LOOK_EVERY_SECONDS = 0.5


class GoogleSignIn:
    service = "Google"

    def __init__(self, security: Security, app: GoogleApp, client_secret: str) -> None:
        """``client_secret`` is the name in the secret store."""
        self._security = security
        self._app = app
        self._client_secret = client_secret
        self._http = TokenService(security)
        self._verifier = secrets.token_urlsafe(48)
        self._door: _Door | None = None

    def start(self) -> str:
        read_secret(self._security, self._client_secret, "client secret")
        self._door = _Door()
        challenge = hashlib.sha256(self._verifier.encode()).digest()
        question = {
            "client_id": self._app.client_id,
            "redirect_uri": self._door.address,
            "response_type": "code",
            "scope": " ".join(("openid", "email", *self._app.scopes)),
            "state": self._door.state,
            "code_challenge": base64.urlsafe_b64encode(challenge).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
            # Without this, Google gives no new sign-in to somebody who agreed before.
            "access_type": "offline",
            "prompt": "consent select_account",
        }
        return f"{_PAGE}?{urlencode(question)}"

    def finish(self, wait_seconds: float) -> tuple[str, str | None] | None:
        assert self._door is not None
        answer = self._door.wait(wait_seconds)
        if answer is None:
            return None
        if "code" not in answer:
            raise explain(answer, self._security)
        token = self._http.ask(
            {
                "grant_type": "authorization_code",
                "code": answer["code"],
                "code_verifier": self._verifier,
                "redirect_uri": self._door.address,
                "client_id": self._app.client_id,
                "client_secret": read_secret(self._security, self._client_secret, "client secret"),
            }
        )
        missing = set(self._app.scopes) - set(str(token.get("scope", "")).split())
        if missing or not token.get("refresh_token"):
            # On the page of Google, a person can leave out a box.
            raise ConnectionProblemError(
                "You did not allow the app to read your files, so it cannot use this sign-in.",
                "Sign in again, and tick the box that lets the app see your files.",
                code="not_allowed",
            )
        account = _email_in(str(token.get("id_token") or ""))
        return json.dumps({"refresh_token": token["refresh_token"], "account": account}), account

    def close(self) -> None:
        if self._door is not None:
            self._door.end()
        self._http.close()


def google_account(security: Security, sign_in: str) -> str | None:
    """Who is signed in now."""
    kept = kept_sign_in(security, sign_in)
    return None if kept is None else str(kept.get("account") or "your account")


def _email_in(id_token: str) -> str | None:
    """It came from Google itself just now, so its signature says nothing new. See
    https://developers.google.com/identity/openid-connect/openid-connect#obtainuserinfo"""
    try:
        claims = id_token.split(".")[1]
        found = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
        return str(found["email"])
    except (IndexError, ValueError, KeyError, TypeError):
        return None


class _Door(HTTPServer):
    """Waits on this computer for the browser that comes back from Google."""

    timeout = _LOOK_EVERY_SECONDS

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Visitor)
        self.state = secrets.token_urlsafe(32)
        self.address = f"http://127.0.0.1:{self.server_address[1]}"
        self.answer: dict[str, str] | None = None
        self._is_closed = False

    def wait(self, seconds: float) -> dict[str, str] | None:
        end = time.monotonic() + seconds
        try:
            while self.answer is None and not self._is_closed and time.monotonic() < end:
                self.handle_request()
        finally:
            self.server_close()
        return self.answer

    def end(self) -> None:
        self._is_closed = True


class _Visitor(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self) -> None:
        door = cast(_Door, self.server)
        asked = {name: values[0] for name, values in parse_qs(urlsplit(self.path).query).items()}
        is_ours = secrets.compare_digest(asked.get("state", "").encode(), door.state.encode())
        if is_ours and ("code" in asked or "error" in asked):
            door.answer = asked
            self._show(200, DONE_PAGE if "code" in asked else ERROR_PAGE)
        else:
            self._show(400, ERROR_PAGE)

    def _show(self, status: int, page: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode())

    def log_message(self, format: str, *args: Any) -> None:
        """The address holds the code, so it goes to no log."""

"""A team server for the tests of the desktop app: `python team_server.py [--key <key> | --new]`.

It is the real engine behind the real login of `security`, with HTTPS and a certificate of a made-up company. Played
is the login service of that company. With `NX_TEST_POSTGRES_URL` the database is PostgreSQL, as on a real server.
Without it, it is SQLite, which does not keep the projects of different people apart.

It prints one line: `{"address": …, "certificate_file": …}`. Then it takes orders, one line in and one line out:

- `browser <person> <address>`: does what the browser of this person does with the address of a sign-in, and prints
  where it ends, or the code to copy.
- `setup code`: prints the code for the first setup. With `--new`, nobody has used it yet.
- `take access` and `give access`: an admin removes the role of the group of Ben, and gives it back.
- `end sessions`: the time of every session is over.
- `emergency code`: an admin makes a code for the day on which the login does not work, and it is printed.
- `away` and `back`: a gateway answers instead of the server.
- `version <version>`: the server is updated, or was set up with an older version. Without one: as this app.

It stops when its input ends.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import ssl
import sys
import tempfile
import threading
import time
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
import pytest
import sqlalchemy as sa
import uvicorn
from nx_engine import __version__
from nx_engine.core import routes as core_routes
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.core.web import problem
from nx_engine.modules.desktop.tests.certificates import make_certificate
from nx_engine.modules.security.identity.oidc import challenge_of
from nx_engine.modules.security.models import SessionRow
from nx_engine.modules.security.service import for_workspace
from nx_engine.modules.security.tests.internet import Internet
from nx_engine.modules.security.tests.login_services import OidcService
from nx_engine.modules.security.tests.team_server import Token, as_server
from nx_engine.testing import new_postgres
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

SETUP_CODE = "made-up-setup-code-0123456789"
API = "/api/v1/security"


class Front:
    """What the core adds for a real server, and the gateway in front of it."""

    def __init__(self, app: ASGIApp, *, key: str | None) -> None:
        self._app = app
        self.version = __version__
        self._key = key
        self.is_away = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        path = scope["path"]
        if self.is_away:
            await send({"type": "http.response.start", "status": 502, "headers": []})
            await send({"type": "http.response.body", "body": b"<h1>Bad gateway</h1>"})
        elif path == "/health/live":
            body = json.dumps({"status": "ok", "version": self.version}).encode()
            headers = [(b"content-type", b"application/json")]
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            await send({"type": "http.response.body", "body": body})
        elif self._key and Request(scope).headers.get("authorization") != f"Bearer {self._key}":
            refused = problem(
                401, "Not signed in to the engine", "core.bad_token", "No token.", "Use the app."
            )
            await refused(scope, receive, send)
        else:
            await self._app(scope, receive, send)


class PlayedServer:
    def __init__(
        self, folder: Path, *, key: str | None, is_new: bool, database_url: str | None
    ) -> None:
        self._patch = pytest.MonkeyPatch()
        self._patch.setenv("NX_SETUP_CODE", SETUP_CODE)
        settings = Settings(
            database_url=database_url,
            data_dir=folder / "server",
            token=secrets.token_urlsafe(),
            allow_fakes=True,
            enable_modules=frozenset({"security", "projects"}),
        )
        self._oidc = OidcService()
        self._internet = Internet(folder)
        self._internet.respond = self._oidc.respond
        if key is None:
            app: Any = as_server(settings, self._patch)
        else:
            app = create_app(settings)
            app.add_middleware(Token, token=settings.token)
        self.front = Front(app, key=key)
        server_file, self.certificate_file = make_certificate(folder / "certificate")
        self._server = uvicorn.Server(
            uvicorn.Config(
                self.front,
                port=0,
                log_level="error",
                ssl_certfile=str(server_file),
                timeout_graceful_shutdown=1,
            )
        )
        # When the setup fails, the program has to end, or the test would wait for it for ever.
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        while not self._server.started:
            assert self._thread.is_alive(), "the server did not start"
            time.sleep(0.02)
        port = self._server.servers[0].sockets[0].getsockname()[1]
        self.address = f"https://localhost:{port}"
        self._browser = httpx.Client(
            verify=ssl.create_default_context(cafile=str(self.certificate_file)),
            trust_env=False,
            timeout=30,
        )
        if key is None and not is_new:
            self._set_up()

    def _set_up(self) -> None:
        """What the first admin of the company does."""
        security = for_workspace()
        # Only the login service is played by the made-up internet.
        self._patch.setattr(security.egress, "_look_up", self._internet.look_up)
        self._internet.play(self._patch)
        security.egress.set_certificate_file(str(self._internet.certificate_file))
        setup = f"Bearer {SETUP_CODE}"
        provider = self._ask("POST", f"{API}/identity/providers/oidc", setup, {
            "name": "Sample login", "issuer": self._oidc.issuer, "client_id": self._oidc.client_id,
            "client_secret": self._oidc.client_secret,
        })["id"]  # fmt: skip
        self._ask("PUT", f"{API}/identity/address", setup, {"address": f"{self.address}/"})
        rule = {"provider_id": provider, "group": "nx-admins", "role": "admin", "project_id": None}
        self._ask("POST", f"{API}/identity/role-rules", setup, rule)
        self._oidc.add("ana", name="Ana Diaz", email="ana@example.com", groups=["nx-admins"])
        self._oidc.add("ben", name="Ben Osei", email="ben@example.com", groups=["claims-builders"])
        self._oidc.add("eve", name="Eve", email="eve@example.com", groups=["canteen"])
        ana = f"Bearer {self._token_of('ana', provider)}"
        projects = {
            name: self._ask("POST", "/api/v1/projects", ana, {
                "name": name, "business_unit": "Sample unit", "owner_name": "Sample Owner",
            })["id"]
            for name in ("Claims", "Payments")
        }  # fmt: skip
        self._provider, self._claims = provider, projects["Claims"]
        self._rule = ""
        self._give_access()

    def _give_access(self) -> None:
        ana = f"Bearer {self._token_of('ana', self._provider)}"
        self._rule = self._ask("POST", f"{API}/identity/role-rules", ana, {
            "provider_id": self._provider, "group": "claims-builders", "role": "builder",
            "project_id": self._claims,
        })["id"]  # fmt: skip

    def _take_access(self) -> None:
        ana = f"Bearer {self._token_of('ana', self._provider)}"
        self._ask("DELETE", f"{API}/identity/role-rules/{self._rule}", ana)

    def _ask(self, method: str, path: str, who: str, body: Any = None) -> Any:
        answer = self._browser.request(
            method, f"{self.address}{path}", json=body, headers={"authorization": who}
        )
        assert answer.is_success, answer.text
        return answer.json() if answer.content else None

    def _token_of(self, person: str, provider: str) -> str:
        verifier = secrets.token_urlsafe(48)
        query = {"provider": provider, "challenge": challenge_of(verifier), "state": "setup"}
        start = httpx.URL(f"{self.address}{API}/sign-in/start", params=query)
        body = {"code": self._browse(person, str(start)), "verifier": verifier, "device": "Setup"}
        return str(self._ask("POST", f"{API}/sign-in/exchange", "", body)["token"])

    def order(self, line: str) -> str:
        what, _, rest = line.strip().partition(" ")
        if what == "browser":
            person, _, address = rest.partition(" ")
            return self._browse(person, address)
        if line.strip() == "setup code":
            return SETUP_CODE
        if line.strip() == "take access":
            self._take_access()
            return "done"
        if line.strip() == "give access":
            self._give_access()
            return "done"
        if line.strip() == "emergency code":
            ana = f"Bearer {self._token_of('ana', self._provider)}"
            place = {"place": "Safe in the office"}
            return str(self._ask("POST", f"{API}/emergency/codes", ana, place)["code"])
        if line.strip() == "end sessions":
            with for_workspace().identity.sessions._sessions.session() as session:
                session.execute(sa.delete(SessionRow))
            return "done"
        if what == "version":
            self.front.version = rest or __version__
            self._patch.setattr(core_routes, "__version__", self.front.version)
            return "done"
        self.front.is_away = {"away": True, "back": False}[what]
        return "done"

    def _browse(self, person: str, address: str) -> str:
        url = address
        while True:
            answer = self._browser.get(url)
            if not answer.is_redirect:
                code = answer.text.partition("<code>")[2].partition("</code>")[0]
                return code or f"{answer.status_code} {answer.text}".replace("\n", " ")
            url = urljoin(url, answer.headers["location"])
            place = urlsplit(url)
            if place.hostname == "127.0.0.1":
                return url
            if url.startswith(self._oidc.issuer):
                brought = self._oidc.sign_in(url, person)
                url = str(httpx.URL(f"{self.address}{API}/sign-in/oidc/answer", params=brought))

    def close(self) -> None:
        self._server.should_exit = True
        self._thread.join(10)
        self._browser.close()
        self._internet.close()
        self._patch.undo()


def say(what: object) -> None:
    sys.stdout.write(f"{json.dumps(what)}\n")
    sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key")
    parser.add_argument("--new", action="store_true")
    args = parser.parse_args()
    os.environ["NX_TEST_SECRET_STORE"] = "memory"
    database: AbstractContextManager[str | None] = (
        new_postgres() if os.environ.get("NX_TEST_POSTGRES_URL") else nullcontext()
    )
    with database as url, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        server = PlayedServer(Path(folder), key=args.key, is_new=args.new, database_url=url)
        said = {"address": server.address, "certificate_file": str(server.certificate_file)}
        say(said)
        for line in sys.stdin:
            say(server.order(line))
        server.close()


if __name__ == "__main__":
    main()

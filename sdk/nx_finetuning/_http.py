"""Sends one call to the app and reads the answer. Only the standard library is used."""

from __future__ import annotations

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from ipaddress import ip_address
from pathlib import Path
from typing import IO, Any

from ._version import __version__

PREFIX = "/api/v1"
LONGEST_PAUSE = 60
"""Seconds that one "too many calls" may hold up a script (proposed)."""

Data = bytes | IO[bytes]


class NxError(Exception):
    """Everything that this package raises. `next_step` says what to do."""

    def __init__(self, detail: str, *, next_step: str = "") -> None:
        self.detail, self.next_step = detail, next_step
        super().__init__(f"{detail}\n{next_step}".strip())


class NotReached(NxError):
    """Nothing answers at the address, or the connection broke."""


class Refused(NxError):
    """The app said no. `code` stays the same in every version, the words can change."""

    def __init__(self, status: int, code: str, detail: str, next_step: str = "") -> None:
        self.status, self.code = status, code
        super().__init__(detail, next_step=next_step)


class VersionMismatch(Refused):
    """The server does not know a call as this package sends it, and has another version."""

    def __init__(self, server: str, refused: Refused) -> None:
        self.server = server
        mine, theirs = _release(__version__), _release(server)
        fits = f"Install nx-finetuning {_text(theirs)}, which fits this server."
        if theirs < mine:
            fits += f" Or update the server to {_text(mine)} or newer."
        else:
            fits += " You get it from the page “API” of the app."
        super().__init__(
            refused.status,
            refused.code,
            f"The server has the version {server}, and this package was made for {_text(mine)}. "
            f"They do not fit here: {refused.detail}",
            fits,
        )


def same_release(server: str) -> bool:
    """A package fits every server that has the same first two numbers."""
    return _release(server) == _release(__version__)


def _release(version: str) -> tuple[int, int]:
    found = re.match(r"(\d+)\.(\d+)", version)
    return (int(found[1]), int(found[2])) if found else (0, 0)


def _text(release: tuple[int, int]) -> str:
    return "{}.{}".format(*release)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The key must not follow a redirect to another computer."""

    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


class Connection:
    """The address and the key. The key is in no message and no `repr`."""

    def __init__(self, address: str, key: str, *, timeout: float) -> None:
        self.address = clean_address(address)
        self._key = key
        self._timeout = timeout
        handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
        if is_this_computer(self.address):
            # The app is on this computer, so no call and no key goes through a proxy.
            handlers.append(urllib.request.ProxyHandler({}))
        self._web = urllib.request.build_opener(*handlers)

    def __repr__(self) -> str:
        return f"Connection({self.address!r})"

    def call(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        data: Data | None = None,
        query: Mapping[str, object] | None = None,
        save_to: Path | None = None,
    ) -> Any:
        """Send one call. `body` goes out as JSON, `data` as it is. With `save_to`, the answer goes
        into this file, piece by piece."""
        address = f"{self.address}{PREFIX}{path}"
        given = {name: _plain(value) for name, value in (query or {}).items() if value is not None}
        if given:
            address += "?" + urllib.parse.urlencode(given, doseq=True)
        headers = {
            "Authorization": f"Bearer {self._key}",
            "User-Agent": f"nx-finetuning/{__version__}",
            "Content-Type": "application/octet-stream",
        }
        if data is None and body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        while True:
            if data is not None and not isinstance(data, bytes):
                headers["Content-Length"] = str(data.seek(0, os.SEEK_END))
                data.seek(0)
            request = urllib.request.Request(address, data=data, method=method, headers=headers)  # noqa: S310
            try:
                with self._web.open(request, timeout=self._timeout) as answer:
                    return _content(answer, save_to)
            except urllib.error.HTTPError as error:
                with error:
                    if error.code == 429:
                        time.sleep(_pause(error.headers.get("Retry-After")))
                        continue
                    raise _refusal(error, self.address) from None
            except (OSError, http.client.HTTPException) as error:  # URLError is an OSError
                reason = getattr(error, "reason", None) or error
                raise NotReached(
                    f"The connection to {self.address} failed: {reason or type(error).__name__}",
                    next_step="Check that the app runs, that its API is turned on, and the address.",
                ) from None


def _content(answer: http.client.HTTPResponse, save_to: Path | None) -> Any:
    if save_to:
        # Under another name first, so that half a file never looks like a whole one.
        partly = save_to.with_name(save_to.name + ".part")
        try:
            with partly.open("wb") as file:
                while piece := answer.read(1 << 20):
                    file.write(piece)
                if answer.length:
                    raise http.client.IncompleteRead(b"", answer.length)
            partly.replace(save_to)
        finally:
            partly.unlink(missing_ok=True)
        return save_to
    content = answer.read()
    is_json = answer.headers.get_content_type() == "application/json"
    if not content:
        return None
    if not is_json:
        return content
    try:
        return json.loads(content)
    except ValueError:
        raise NotReached("The answer broke off.", next_step="Try again.") from None


def _refusal(error: urllib.error.HTTPError, address: str) -> NxError:
    if 300 <= error.code < 400:
        return NotReached(
            f"{address} sends to another address: {error.headers.get('Location')}",
            next_step="The key is not sent there by itself. If that address is right, use it from the start.",
        )
    try:
        problem = json.loads(error.read())
        return Refused(
            error.code, problem["code"], problem["detail"], problem.get("next_step") or ""
        )
    except (ValueError, KeyError, TypeError, OSError, http.client.HTTPException):
        pass
    if error.code in (502, 503, 504):
        return NotReached(
            f"{address} answers with the status {error.code}. The app behind it is away.",
            next_step="Try again in a moment.",
        )
    return Refused(
        error.code,
        "",
        f"{address} answers with the status {error.code}, and not as Nx FineTuningApp does.",
        "Check the address.",
    )


def _pause(asked: str | None) -> float:
    return min(int(asked), LONGEST_PAUSE) if asked and asked.isdecimal() else 1


def _plain(value: object) -> object:
    if isinstance(value, bool):
        return str(value).lower()
    return value


def is_this_computer(address: str) -> bool:
    host = urllib.parse.urlsplit(address).hostname or ""
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")


def clean_address(address: str) -> str:
    """The address without a slash at the end. A key goes over the network only through HTTPS."""
    parts = urllib.parse.urlsplit(address.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise NxError(
            f"“{address}” is not an address.",
            next_step="It begins with https://, or with http:// for the app on this computer.",
        )
    if parts.username is not None or parts.query or parts.fragment:
        raise NxError(
            "The address holds a name, a password or something after a question mark.",
            next_step="Enter only the address of the server.",
        )
    clean = f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/").removesuffix(PREFIX)
    if parts.scheme == "http" and not is_this_computer(clean):
        raise NxError(
            f"{clean} has no encryption, so everybody on the way could read the key.",
            next_step="Use the address with https://.",
        )
    return clean


Say = Callable[[str], object]

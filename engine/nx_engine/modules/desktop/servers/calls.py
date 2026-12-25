"""The requests that the engine itself sends to a team server, and what is wrong when one fails."""

from __future__ import annotations

import json
import ssl
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import httpx

from nx_engine.contracts.desktop import (
    NotATeamServerError,
    ServerAwayError,
    ServerCertificateError,
    ServerInternalError,
    ServerProblemError,
    ServerUnclearError,
)
from nx_engine.contracts.security import EgressPurpose, EgressRefusal, EgressRefusedError, Security
from nx_engine.core import registry
from nx_engine.modules.desktop.servers.address import host_of

PURPOSE = EgressPurpose.__members__.get("TEAM_SERVER", EgressPurpose.EXPORT)
"""Asked for on #20. Until dev200 adds a purpose of its own, it counts as a system that the user chose."""
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
MAX_ANSWER = 1_000_000
AWAY = frozenset({502, 503, 504})
"""What a gateway in front of the server says when the server itself is away."""

_BEFORE_SENDING = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)
_WRONG_NAME, _EXPIRED, _NOT_YET = 62, 10, 9
"""Results of OpenSSL's check: https://docs.openssl.org/3.5/man3/X509_STORE_CTX_get_error/"""


@contextmanager
def explained(address: str, method: str = "GET") -> Iterator[None]:
    """Turn whatever stops a connection into a sentence that the user can act on."""
    host = host_of(address)
    try:
        yield
    except EgressRefusedError as error:
        if error.refusal is EgressRefusal.INTERNAL_ADDRESS and error.can_be_allowed:
            raise ServerInternalError(host) from error
        if error.refusal is EgressRefusal.NAME_NOT_FOUND:
            raise ServerAwayError(host, "is not known in this network") from error
        if error.refusal is EgressRefusal.OFFLINE_MODE:
            raise ServerAwayError(host, "was not asked, because the app works offline") from error
        raise
    except httpx.HTTPError as error:
        if wrong := _certificate_error(error):
            raise _about_certificate(host, wrong) from error
        if method != "GET" and not isinstance(error, _BEFORE_SENDING):
            raise ServerUnclearError(host) from error
        raise ServerAwayError(host) from error


def _certificate_error(error: BaseException | None) -> ssl.SSLCertVerificationError | None:
    while error is not None:
        if isinstance(error, ssl.SSLCertVerificationError):
            return error
        error = error.__cause__ or error.__context__
    return None


def _about_certificate(host: str, error: ssl.SSLCertVerificationError) -> ServerCertificateError:
    # Windows and macOS check with their own functions, which give no number of OpenSSL.
    code = getattr(error, "verify_code", 0)
    text = f"{getattr(error, 'verify_message', '')} {error}".lower()
    tell = "Tell the person who runs the server. The app does not connect until this is repaired."
    if code == _EXPIRED or "expired" in text:
        return ServerCertificateError(host, "has expired", tell)
    if code == _NOT_YET or "not yet valid" in text:
        return ServerCertificateError(
            host,
            "is not valid yet",
            "Check the date and the time of this computer. If they are right, tell the person who runs the "
            "server.",
        )
    if code == _WRONG_NAME or "mismatch" in text or "not valid for" in text:
        return ServerCertificateError(host, "belongs to another name", tell)
    return ServerCertificateError(
        host,
        "comes from an authority that this computer does not know",
        "If your company has a certificate authority of its own, ask IT to install its certificate on this "
        "computer. The app uses the list of the system.",
    )


def ask(
    address: str,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: Mapping[str, Any] | None = None,
    timeout: httpx.Timeout = TIMEOUT,
) -> httpx.Response:
    """One request with a short answer."""
    headers = {"accept": "application/json"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    egress = registry.get(Security).egress
    with (
        explained(address, method),
        egress.client(PURPOSE, timeout=timeout) as client,
        client.stream(method, f"{address}{path}", headers=headers, json=body) as answer,
    ):
        content = bytearray()
        for part in answer.iter_bytes():
            content += part
            if len(content) > MAX_ANSWER:
                raise NotATeamServerError(host_of(address))
        kept = httpx.Response(
            answer.status_code,
            headers={"content-type": answer.headers.get("content-type", "")},
            content=bytes(content),
        )
    if kept.status_code in AWAY and problem_in(kept) is None:
        raise ServerAwayError(host_of(address))
    return kept


def json_in(answer: httpx.Response) -> dict[str, Any]:
    """The object of an answer, or an empty one."""
    try:
        found = json.loads(answer.content)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def problem_in(answer: httpx.Response) -> ServerProblemError | None:
    """What the server says in the format of the app, or None when something else has answered."""
    found = json_in(answer)
    code, detail = found.get("code"), found.get("detail")
    if answer.is_success or not isinstance(code, str) or not isinstance(detail, str):
        return None
    return ServerProblemError(
        answer.status_code,
        code[:100],
        str(found.get("title") or "The team server refused this")[:200],
        detail[:2000],
        str(found.get("next_step") or "Try again later.")[:1000],
    )


def good(address: str, answer: httpx.Response) -> dict[str, Any]:
    """The content, or the reason of the server."""
    if answer.is_success:
        return json_in(answer)
    raise problem_in(answer) or NotATeamServerError(host_of(address))

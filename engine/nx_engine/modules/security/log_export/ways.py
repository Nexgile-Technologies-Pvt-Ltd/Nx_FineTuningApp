"""How entries get to a SIEM, and how the app knows that they arrived.

Each way returns when the SIEM has confirmed the whole group, and raises when it is not sure. Then the
same group goes out again later. So nothing is lost and the order stays, but after a break some entries
can arrive twice. Each has an ID and a number, so the SIEM can tell.
"""

from __future__ import annotations

import json
import socket
import ssl
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx

from nx_engine.contracts.security import AuditEntry, EgressPurpose, Secret, SecurityError
from nx_engine.modules.security.egress import network
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.log_export.formats import Shorten, ocsf, syslog

type Kind = Literal["splunk", "web", "syslog"]

TIME_LIMIT: Final = 20.0
"""Seconds for a group to be sent and confirmed (proposed)."""
LARGEST: Final = 900_000
"""Bytes in one group. Some services take no more than 1 MB at once (proposed)."""
SPLUNK_PATH: Final = "/services/collector/event"
_SCHEMES: Final = {
    "splunk": ("https", "http"), "web": ("https", "http"), "syslog": ("tls", "tcp"),
}  # fmt: skip


class NotArrivedError(SecurityError):
    code = "security.log_not_sent"
    status = 502
    title = "The SIEM did not take the entries"
    next_step = "The app tries again by itself. Check the SIEM and its address."


class TargetSettingsError(SecurityError):
    code = "security.log_target_not_valid"
    status = 422
    title = "This cannot be used"


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetSettings:
    url: str
    internal: bool = False
    """The admin says that the address is inside the network of the company."""
    header: str = "Authorization"
    """Only for `web`: where the token goes."""
    short_names: bool = False


def checked(kind: Kind, settings: TargetSettings) -> TargetSettings:
    """Raises TargetSettingsError with what to do. Never repeats a password from the address."""
    try:
        parts = urlsplit(settings.url.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        host, port, parts = None, None, urlsplit("")
    if not host or parts.scheme not in _SCHEMES[kind]:
        example = {
            "splunk": "https://splunk.example.com:8088",
            "web": "https://siem.example.com/events",
            "syslog": "tls://siem.example.com:6514",
        }[kind]
        raise TargetSettingsError(
            "This is not an address for this way.", next_step=f"Enter one such as {example}."
        )
    if parts.username or parts.password or parts.fragment:
        raise TargetSettingsError(
            "The address holds a user name, a password or a “#”.",
            next_step="Leave it out of the address, and enter the token in its own field.",
        )
    path = parts.path
    if kind == "syslog" and (path.strip("/") or parts.query):
        raise TargetSettingsError(
            "An address for syslog has only a name and a port.",
            next_step="Leave out what comes after the port.",
        )
    if kind == "splunk" and not path.strip("/"):
        path = SPLUNK_PATH
    if kind == "web" and not (
        settings.header.isascii() and settings.header.replace("-", "").isalnum()
    ):
        raise TargetSettingsError(
            "This is not the name of a header.", next_step="Enter one such as Authorization."
        )
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc += f":{port}"
    if kind == "syslog":
        path = ""
    url = urlunsplit((parts.scheme, netloc, path, parts.query, ""))
    return TargetSettings(
        url=url,
        internal=settings.internal,
        header=settings.header if kind == "web" else "Authorization",
        short_names=settings.short_names,
    )


class Ways:
    """Sends a group of entries. Raises NotArrivedError, or EgressRefusedError when it may not."""

    def __init__(self, egress: EgressService, *, time_limit: float = TIME_LIMIT) -> None:
        self._egress = egress
        self._time_limit = time_limit

    def send(
        self,
        kind: Kind,
        settings: TargetSettings,
        token: Secret | None,
        entries: Sequence[AuditEntry],
        *,
        channel: str,
        shorten: Shorten | None,
    ) -> int:
        """Send as many of the first entries as fit into one group, and return how many."""
        write: Callable[[AuditEntry], bytes]
        if kind == "syslog":
            write = lambda entry: _framed(syslog(entry, shorten))  # noqa: E731
        elif kind == "splunk":
            write = lambda entry: _json(_for_splunk(entry, shorten))  # noqa: E731
        else:
            write = lambda entry: _json(ocsf(entry, shorten))  # noqa: E731
        group: list[bytes] = []
        size = 0
        for entry in entries:
            text = write(entry)
            if group and size + len(text) > LARGEST:
                break
            group.append(text)
            size += len(text) + 1
        if kind == "syslog":
            self._over_syslog(settings.url, b"".join(group))
        elif kind == "splunk":
            headers = {"x-splunk-request-channel": channel}
            if token:
                headers["authorization"] = f"Splunk {token.reveal()}"
            self._post(settings.url, b"\n".join(group), headers)
        else:
            headers = {settings.header.lower(): token.reveal()} if token else {}
            self._post(settings.url, b"[" + b",".join(group) + b"]", headers)
        return len(group)

    def _post(self, url: str, body: bytes, headers: dict[str, str]) -> None:
        headers = {"content-type": "application/json", **headers}
        with (
            _in_our_words(),
            self._egress.client(
                EgressPurpose.EXPORT, timeout=self._time_limit, follow_redirects=False
            ) as client,
        ):
            answer = client.post(url, content=body, headers=headers)
        if answer.is_success:
            return
        if answer.status_code in (401, 403):
            raise NotArrivedError(
                f"The SIEM did not accept the token (HTTP {answer.status_code}).",
                next_step="Make a new token there, and enter it here.",
            )
        raise NotArrivedError(f"The SIEM answered with HTTP {answer.status_code}.")

    def _over_syslog(self, url: str, body: bytes) -> None:
        """Syslog has no answer that says "I have it" (RFC 5425, section 6.3). But a receiver that has
        read everything up to the end of the connection closes its side as well. So each group has a
        connection of its own, and it has arrived when the other side has closed without an error."""
        with (
            _in_our_words(),
            self._egress.connection(url, EgressPurpose.EXPORT) as connection,
        ):
            permit = connection.permit
            plain = _connect(permit.addresses, permit.port, self._time_limit)
            try:
                if permit.scheme == "tls":
                    trusted = network.trusted_certificates(self._egress.certificate_file)
                    plain = trusted.wrap_socket(plain, server_hostname=permit.host)
                plain.sendall(body)
                connection.count(sent=len(body))
                _wait_until_read(plain)
            finally:
                plain.close()


def _connect(addresses: Sequence[str], port: int, time_limit: float) -> socket.socket:
    failure: OSError | None = None
    for address in addresses:
        try:
            to = (address, port)
            return socket.create_connection(to, time_limit)  # egress: inside egress.connection()
        except OSError as error:
            failure = error
    raise failure or OSError("No address answered.")


def _wait_until_read(connection: socket.socket) -> None:
    """Say that nothing more comes, and wait until the other side ends as well."""
    if isinstance(connection, ssl.SSLSocket):
        try:
            connection = connection.unwrap()
        except ssl.SSLEOFError:
            return  # it closed without a word of goodbye, after it had read ours
    connection.shutdown(socket.SHUT_WR)
    while connection.recv(4096):
        pass


@contextmanager
def _in_our_words() -> Iterator[None]:
    """The text of a library could name an address inside the network."""
    try:
        yield
    except ssl.SSLCertVerificationError as error:
        raise NotArrivedError(
            "The certificate of the SIEM is not trusted here.",
            next_step=(
                "Open “Outgoing connections”, and choose the file with your company's certificates."
            ),
        ) from error
    except (TimeoutError, httpx.TimeoutException) as error:
        raise NotArrivedError("The SIEM did not confirm the entries in time.") from error
    except (OSError, httpx.HTTPError) as error:
        if isinstance(error.__cause__, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY" in str(
            error
        ):
            raise NotArrivedError(
                "The certificate of the SIEM is not trusted here.",
                next_step=(
                    "Open “Outgoing connections”, and choose the file with your company's "
                    "certificates."
                ),
            ) from error
        raise NotArrivedError("The app could not reach the SIEM.") from error


def _for_splunk(entry: AuditEntry, shorten: Shorten | None) -> dict[str, Any]:
    """The token in Splunk decides on the index and the source type."""
    return {
        "time": round(entry.at.timestamp(), 3),
        "source": "nx-finetuningapp",
        "event": ocsf(entry, shorten),
    }


def _json(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _framed(message: bytes) -> bytes:
    """The length first, so that a message can hold anything (RFC 5425, section 4.3)."""
    return b"%d %s" % (len(message), message)


__all__: Sequence[str] = [
    "Kind", "NotArrivedError", "TargetSettings", "TargetSettingsError", "Ways", "checked",
]  # fmt: skip

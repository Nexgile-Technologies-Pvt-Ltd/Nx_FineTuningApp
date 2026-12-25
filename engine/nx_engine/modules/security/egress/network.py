"""How this computer reaches others: names, the company's proxy and its certificates."""

from __future__ import annotations

import contextlib
import os
import socket
import ssl
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from nx_engine.contracts.security import SecurityError
from nx_engine.modules.security.egress import guard

type LookUp = Callable[[str, int], Sequence[str]]
"""Gives the IP addresses of a name. Raises OSError when there are none."""

SYSTEM_PROXY = "system"
NO_PROXY = "none"


class ProxyError(SecurityError):
    code = "security.proxy_not_usable"
    next_step = "Open Security, then “Outgoing connections”, and check the proxy."


class CertificateError(SecurityError):
    code = "security.certificate_not_usable"
    next_step = "Choose a file with certificates in the PEM format."


def look_up(host: str, port: int) -> Sequence[str]:
    with guard.allowed(names=[host]):
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(entry[4][0]) for entry in found))


@dataclass(frozen=True, slots=True)
class Proxy:
    host: str
    port: int
    url: str
    """Can hold a user name and a password, so it is never shown or logged."""

    def __repr__(self) -> str:
        return f"Proxy({self.host}:{self.port})"


def read_proxy(url: str) -> Proxy:
    text = url if "://" in url else f"http://{url}"
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ProxyError("The address of the proxy is not valid.") from None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ProxyError("The app can use HTTP and HTTPS proxies. This one is another kind.")
    return Proxy(parts.hostname, port or (443 if parts.scheme == "https" else 80), text)


def system_proxy(scheme: str, host: str) -> Proxy | None:
    """The proxy in the settings of the operating system, or in HTTPS_PROXY and NO_PROXY.

    A proxy script (a PAC file) is not read here."""
    with guard.allowed(names=[host]):  # on Windows this can look the name up
        if urllib.request.proxy_bypass(host):
            return None
    url = _system_proxies().get(scheme) or _system_proxies().get("all")
    return read_proxy(url) if url else None


def _system_proxies() -> Mapping[str, str]:
    proxies = urllib.request.getproxies()
    for url in proxies.values():
        with contextlib.suppress(ProxyError):
            proxy = read_proxy(url)
            guard.close_way_out(proxy.host, proxy.port)
    return proxies


def close_ways_out() -> None:
    """A library that uses the proxy by itself would get out through this computer."""
    _system_proxies()


type FileVersion = tuple[str, int, int] | None


def version_of(certificate_file: str | None) -> FileVersion:
    """Changes when somebody chooses another file, or replaces this one. A client that lives long
    then builds its connections anew."""
    if not certificate_file:
        return None
    try:
        found = os.stat(certificate_file)
    except OSError:
        return certificate_file, 0, 0  # `trusted_certificates` says what is wrong
    return certificate_file, found.st_mtime_ns, found.st_size


def trusted_certificates(extra_file: str | None) -> ssl.SSLContext:
    """The certificates that the operating system trusts, which includes those that a
    company installed there, and one more file if the user chose one."""
    import truststore

    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if extra_file:
        try:
            context.load_verify_locations(cafile=os.fspath(Path(extra_file)))
        except (OSError, ssl.SSLError):
            text = "The file with the company's certificates cannot be read."
            raise CertificateError(text) from None
    return context

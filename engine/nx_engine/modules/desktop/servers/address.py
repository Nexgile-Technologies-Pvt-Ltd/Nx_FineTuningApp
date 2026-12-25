"""The address of a team server, and whether its version and this app fit together."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from nx_engine.contracts.desktop import AppTooOldError, ServerAddressInvalidError

THIS_COMPUTER = frozenset({"localhost", "127.0.0.1"})
VERSION = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})([.+-][\w.+-]{1,50})?", re.ASCII)


def read_address(text: str) -> str:
    """Scheme, name and port. Whatever stands behind them, such as a page that the user copied, goes away."""
    text = text.strip()
    if "://" not in text:
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        host, port = parts.hostname or "", parts.port
        host = host.encode("idna").decode("ascii") if ":" not in host else f"[{host}]"
    except (ValueError, UnicodeError):
        raise ServerAddressInvalidError from None
    fits = parts.scheme == "https" or (parts.scheme == "http" and host in THIS_COMPUTER)
    if not fits or not host or "@" in parts.netloc or re.search(r"[\s\\%]", host):
        raise ServerAddressInvalidError
    usual = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{host}" + (f":{port}" if port not in (None, usual) else "")


def host_of(address: str) -> str:
    return urlsplit(address).hostname or address


def port_of(address: str) -> int:
    parts = urlsplit(address)
    return parts.port or (443 if parts.scheme == "https" else 80)


def _numbers(version: str) -> tuple[int, int, int]:
    found = VERSION.fullmatch(version)
    return (int(found[1]), int(found[2]), int(found[3])) if found else (0, 0, 0)


def check_version(server: str, oldest_app: str | None, app: str) -> None:
    """A server can name the oldest app that it works with. Without that, the first two numbers of the app
    must not be behind those of the server: only the last number stands for changes that no screen sees."""
    if oldest_app is not None and VERSION.fullmatch(oldest_app):
        if _numbers(app) < _numbers(oldest_app):
            raise AppTooOldError(server, oldest_app, app)
    elif _numbers(app)[:2] < _numbers(server)[:2]:
        major, minor, _ = _numbers(server)
        raise AppTooOldError(server, f"{major}.{minor}.0", app)

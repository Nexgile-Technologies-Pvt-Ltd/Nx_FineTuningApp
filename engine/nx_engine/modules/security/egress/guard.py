"""Stop each connection that did not go through the check.

A library can open a connection by itself, for example to count its users. Python tells
an "audit hook" about each socket before it connects, and the hook can refuse. Once
installed, it cannot be removed.

What it sees: every connection and name lookup that Python code makes with the `socket`
module, and so also `requests`, `urllib`, `asyncio` on Linux and macOS, and others built
on them. What it does not see: a library that opens sockets in its own C or Rust code,
`asyncio` on Windows, and other processes. The network test finds those.

This file needs only the standard library, so that a worker can use it too.
"""

from __future__ import annotations

import ipaddress
import socket
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class _Allowed:
    names: frozenset[str] = frozenset()
    addresses: frozenset[str] = frozenset()


_NOTHING = _Allowed()
_allowed: ContextVar[_Allowed] = ContextVar("nx_allowed_connections", default=_NOTHING)

type Refuse = Callable[[str, int], BaseException]
"""Gets the host and the port of a connection that nobody declared, and gives the error."""

_refuse: Refuse | None = None
_installed = False
_ways_out: frozenset[tuple[str, int]] = frozenset()


@contextmanager
def allowed(*, names: Iterable[str] = (), addresses: Iterable[str] = ()) -> Iterator[None]:
    """Within this block, and only in this thread or task, these may be used."""
    now = _allowed.get()
    token = _allowed.set(
        _Allowed(now.names | frozenset(names), now.addresses | frozenset(addresses))
    )
    try:
        yield
    finally:
        _allowed.reset(token)


@contextmanager
def permit(host: str) -> Iterator[None]:
    """For the database and the storage of the team server. Its admin named them, not a user. See
    `core/outside.py`."""
    with allowed(names=[host]):
        found = {str(it[4][0]) for it in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    with allowed(names=[host], addresses=found):
        yield


def close_way_out(host: str, port: int) -> None:
    """Some companies run a proxy on each computer. A connection to it stays on this
    computer at first, and then goes out. So it needs the check, like any other."""
    global _ways_out
    _ways_out |= {("127.0.0.1" if host == "localhost" else host, port)}


def install(refuse: Refuse) -> None:
    """Call this once, when the process starts. A second call only changes `refuse`."""
    global _refuse, _installed
    _refuse = refuse
    if not _installed:
        sys.addaudithook(_hook)
        if sys.platform == "win32":
            from asyncio.windows_events import IocpProactor

            tell_about(IocpProactor)
        _installed = True


def tell_about(proactor: Any) -> None:
    """On Windows, `asyncio` calls the system itself (`ConnectEx`, `WSASendTo`), and no hook hears of it. So a
    library could reach an address there that it knows by its number. This tells the hook first."""
    connect, sendto = proactor.connect, proactor.sendto

    def told_connect(self: Any, conn: socket.socket, address: Any) -> Any:
        sys.audit("socket.connect", conn, address)
        return connect(self, conn, address)

    def told_sendto(
        self: Any, conn: socket.socket, buf: Any, flags: int = 0, addr: Any = None
    ) -> Any:
        sys.audit("socket.sendto", conn, addr)
        return sendto(self, conn, buf, flags, addr)

    proactor.connect, proactor.sendto = told_connect, told_sendto


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if not event.startswith("socket.") or _refuse is None:
        return
    if event in {"socket.connect", "socket.sendto", "socket.sendmsg"}:
        used, address = args[0], args[1]
        if address is None or used.family not in {socket.AF_INET, socket.AF_INET6}:
            return  # already connected, or a pipe between processes of this computer
        host, port = str(address[0]), int(address[1])
        if not _may_connect(host, port):
            raise _refuse(host, port)
    elif event in {"socket.getaddrinfo", "socket.gethostbyname"}:
        host = args[0].decode("ascii", "replace") if isinstance(args[0], bytes) else args[0]
        port = args[1] if len(args) > 1 and isinstance(args[1], int) else 0
        if host is not None and not _may_look_up(str(host)):
            raise _refuse(str(host), port)


def _may_connect(host: str, port: int) -> bool:
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        # A name in `connect`. Python looks it up without telling, so it is refused,
        # except for this computer.
        return host in {"", "localhost"}
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback and (str(ip), port) not in _ways_out:
        return True
    return str(ip) in _allowed.get().addresses


def _may_look_up(host: str) -> bool:
    name = host.rstrip(".").lower()
    if name in {"", "localhost"} or name == socket.gethostname().lower():
        return True
    try:
        ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        return name in _allowed.get().names
    return True  # an address needs no lookup, and `connect` is checked by itself

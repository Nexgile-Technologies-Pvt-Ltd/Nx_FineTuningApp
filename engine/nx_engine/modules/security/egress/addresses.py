"""What a URL points to, and whether an IP address is inside the network."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_PORTS = {
    "https": 443,
    "wss": 443,
    "http": 80,
    "ws": 80,
    "ssh": 22,
    "sftp": 22,
    "smtps": 465,
    "smtp": 587,
    "smb": 445,
    "tls": 6514,
    "tcp": 514,
}
"""The schemes the app knows. Every other one is refused. The last two are for syslog."""

NOT_ENCRYPTED = frozenset({"http", "ws", "tcp"})
"""`smtp` is not here: the notification module has to use STARTTLS on it."""

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})

CLOUD_HOST = "169.254.169.254"
"""Here a cloud tells a computer who it is. Behind a proxy, that would be the identity of the proxy."""

type Ip = ipaddress.IPv4Address | ipaddress.IPv6Address

# Addresses in these ranges carry an IPv4 address inside.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class BadAddressError(ValueError):
    """The text is for the user, and never repeats the URL: it can hold a password."""


@dataclass(frozen=True, slots=True)
class Target:
    scheme: str
    host: str
    port: int


def read_url(url: str) -> Target:
    if not isinstance(url, str) or any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url:
        raise BadAddressError("This is not a valid address.")
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname or ""
    except ValueError:
        raise BadAddressError("This is not a valid address.") from None
    if parts.scheme not in DEFAULT_PORTS:
        raise BadAddressError("The app does not know this kind of address.")
    if port == 0:
        raise BadAddressError("Port 0 is not a valid port.")
    return Target(parts.scheme, clean_host(host), port or DEFAULT_PORTS[parts.scheme])


def clean_host(host: str) -> str:
    """One way to write a name: small letters, ASCII, no dot at the end."""
    host = host.strip().rstrip(".").lower()
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        pass
    try:
        name = host if host.isascii() else host.encode("idna").decode("ascii")
    except UnicodeError:
        raise BadAddressError("This is not a valid name of a computer.") from None
    labels = name.split(".")
    if len(name) > 253 or not all(
        0 < len(label) <= 63 and all(c.isalnum() or c in "-_" for c in label) for label in labels
    ):
        raise BadAddressError("This is not a valid name of a computer.")
    return name


def clean_rule_host(host: str) -> str:
    """A name, an address, or `*.` and a name with at least two parts."""
    if not host.strip().startswith("*."):
        return clean_host(host)
    rest = clean_host(host.strip()[2:])
    if "." not in rest or _is_ip(rest):
        raise BadAddressError("A star needs a name with at least two parts, as in *.example.com.")
    return f"*.{rest}"


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def covers(rule_host: str, host: str) -> bool:
    if rule_host.startswith("*."):
        return host.endswith(rule_host[1:]) and not _is_ip(host)
    return host == rule_host


def real_ip(address: str) -> Ip:
    """The address behind an IPv6 address that only wraps an IPv4 one."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        inside = ip.ipv4_mapped or ip.sixtofour
        if inside is not None:
            return inside
        if ip in _NAT64:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def is_internal(address: str) -> bool:
    """Not on the public internet: this computer, the local network, a carrier's own
    network, or the address where a cloud gives out its keys (169.254.169.254)."""
    return not real_ip(address).is_global


def is_loopback(address: str) -> bool:
    return real_ip(address).is_loopback


def can_be_a_target(address: str) -> bool:
    ip = real_ip(address)
    return not (ip.is_multicast or ip.is_unspecified or str(ip) == "255.255.255.255")

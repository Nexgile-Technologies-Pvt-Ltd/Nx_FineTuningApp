"""Contract of `desktop`: what the desktop app needs from the engine for itself.

The app has no way to the network of its own. It asks here for the files of an update, so that they go
through `security.egress` like every other connection. See docs/decisions/E03.6.md.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from nx_engine.core.errors import InvalidError, NotAvailableError, NotFoundError, RefusedError


@dataclass(frozen=True, slots=True)
class UpdateFile:
    """A file of a release, on its way."""

    start: int
    """The first byte that comes. 0 when the server cannot go on in the middle."""
    chunks: Iterator[bytes]
    """Close it, or read it to the end. Raises `httpx.TransportError` when the connection breaks off."""


class UpdateAddressInvalidError(InvalidError):
    """Not the address of a folder over HTTPS."""

    code = "desktop.update_address_invalid"

    def __init__(self) -> None:
        super().__init__(
            "The update address has to start with “https://” and lead to a folder.",
            next_step="Correct the address in the settings, for example “https://updates.example.com/app”.",
        )


class UpdateAddressNotAllowedError(RefusedError):
    """Nobody has allowed a connection to this address for updates."""

    code = "desktop.update_address_not_allowed"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"The app may not connect to {host} for updates yet.",
            next_step="Allow the address in the settings under “Updates” if you trust it.",
        )


class UpdateAddressInternalError(RefusedError):
    """The address leads into the own network, which needs a permission of its own."""

    code = "desktop.update_address_internal"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"{host} is a computer inside your network, and the app may not connect to it yet.",
            next_step="Allow it in the settings under “Updates” if your company keeps its updates there.",
        )


class UpdateServerAwayError(NotAvailableError):
    """The server does not answer, or answers with an error."""

    code = "desktop.update_server_away"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"The update server {host} does not answer.",
            next_step="Nothing to do. The app tries again later. If this lasts for days, check the address.",
        )


class UpdateFileMissingError(NotFoundError):
    """The server answers, and does not have the file."""

    code = "desktop.update_file_missing"

    def __init__(self, host: str, name: str) -> None:
        super().__init__(
            f"{host} has no file “{name}” at the update address.",
            next_step="Check the update address in the settings, or ask IT.",
        )


@runtime_checkable
class Desktop(Protocol):
    """What the desktop app asks for. No other module needs it."""

    def open_update_file(self, address: str, name: str, start: int = 0) -> UpdateFile:
        """Ask the update address for one file, from the byte `start` on.

        Raises one of the errors above, or `EgressRefusedError` when the company or the offline mode
        forbids the connection.
        """
        ...

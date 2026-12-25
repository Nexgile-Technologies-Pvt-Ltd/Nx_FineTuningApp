"""Stand-in for `desktop`. There is never an update."""

from __future__ import annotations

from nx_engine.contracts.desktop import UpdateFile, UpdateServerAwayError


class FakeDesktop:
    """Plays a computer without a network."""

    def open_update_file(self, address: str, name: str, start: int = 0) -> UpdateFile:
        raise UpdateServerAwayError(address)

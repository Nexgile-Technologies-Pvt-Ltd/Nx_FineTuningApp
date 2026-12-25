"""What `desktop` does."""

from __future__ import annotations

from nx_engine.contracts.desktop import Desktop, UpdateFile
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.core import registry
from nx_engine.modules.desktop.updates import open_file


def create() -> Desktop:
    """Return the implementation of this module's contract. The registry calls this once."""
    return DesktopService()


class DesktopService:
    def open_update_file(self, address: str, name: str, start: int = 0) -> UpdateFile:
        client = registry.get(Security).egress.client(EgressPurpose.APP_UPDATE)
        return open_file(client, address, name, start)

"""What `publishing` does. `arrivals.py` is the side of the team server, and `sending.py` the one of the desktop."""

from __future__ import annotations

from nx_engine.contracts.publishing import Origin, Publishing
from nx_engine.core import host

from . import arrivals, sending


def create() -> Publishing:
    """Return the implementation of this module's contract. The registry calls this once."""
    return PublishingService()


class PublishingService:
    """What other modules ask."""

    def origin_of(self, version_id: str) -> Origin | None:
        return arrivals.origin_of(version_id)


def start() -> None:
    """Remove what nobody will finish, now and every hour."""
    host.every_hour(arrivals.tidy if host.current().is_server else sending.tidy)

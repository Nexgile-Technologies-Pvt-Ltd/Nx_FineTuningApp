"""Stand-in for `publishing`. Everything it returns is made up."""

from __future__ import annotations

from nx_engine.contracts.publishing import Origin


class FakePublishing:
    """Every version was made here."""

    def origin_of(self, version_id: str) -> Origin | None:
        return None

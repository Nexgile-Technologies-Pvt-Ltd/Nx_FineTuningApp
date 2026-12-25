"""Which region an address is in, when its name says so.

Only the names of the clouds count that are made from the region, and that nobody else can have. Everything
else an admin has to say, because the network address of a computer proves nothing about its place.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Final

from nx_engine.contracts.security import EgressPurpose, SecurityError

CARRY_DATA: Final = frozenset(
    {
        EgressPurpose.MODEL_CALL, EgressPurpose.TRAINING_SERVER, EgressPurpose.NOTIFICATION,
        EgressPurpose.TEAM_SERVER, EgressPurpose.TICKETS, EgressPurpose.DOCUMENT_READING,
        EgressPurpose.EXPORT,
    }
)  # fmt: skip
"""Here content of the organisation, or something about it, goes to the other side. The others only fetch, or
ask who somebody is."""

_NAME: Final = re.compile(r"[a-z0-9][a-z0-9-]{1,59}")
_AWS: Final = (".amazonaws.com", ".amazonaws.com.cn", ".api.aws", ".amazonaws.eu")
_AFTER_THE_REGION: Final = {"vpce", "elb", "es", "rds"}
_AWS_REGION: Final = re.compile(r"[a-z]{2,5}(?:-[a-z]+)+-\d{1,2}")
_GOOGLE: Final = ".googleapis.com"
_GOOGLE_REGION: Final = r"[a-z]+-[a-z]+\d{1,2}"
_AZURE: Final = re.compile(
    r"(?:^|\.)([a-z]+\d?)\.(?:api\.cognitive\.microsoft\.com|models\.ai\.azure\.com|"
    r"inference\.ml\.azure\.com|azurecontainerapps\.io)$"
)


class RegionNotValidError(SecurityError):
    code = "security.region_not_valid"
    status = 422
    title = "This region cannot be used"
    next_step = "Correct the entry, then save it again."


def clean_region(text: str) -> str:
    """As the clouds write it: small letters, digits and “-”."""
    region = text.strip().lower()
    if not _NAME.fullmatch(region):
        raise RegionNotValidError(
            f"“{text.strip()[:60]}” is not the name of a region.",
            next_step="Write it as your cloud does, for example eu-central-1 or germanywestcentral. For your "
            "own computers any name with letters, digits and “-” is fine.",
        )
    return region


@lru_cache(maxsize=1024)
def region_in(host: str) -> str | None:
    """The region in the name of this computer, or None when the name does not say it."""
    host = host.lower()
    if host.endswith(_AWS):
        # What a customer can choose, such as a bucket named eu-central-1, stands before the part of AWS.
        parts = host.removesuffix(next(it for it in _AWS if host.endswith(it))).split(".")
        if parts[-1] in _AFTER_THE_REGION:
            parts.pop()
        return parts[-1] if parts and _AWS_REGION.fullmatch(parts[-1]) else None
    if host.endswith(_GOOGLE):
        name = host.removesuffix(_GOOGLE)
        found_ = re.fullmatch(rf"({_GOOGLE_REGION})-[a-z]+|[a-z]+\.({_GOOGLE_REGION})\.rep", name)
        return (found_[1] or found_[2]) if found_ else None
    if azure := _AZURE.search(host):
        return azure[1]
    return None


def said(regions: tuple[str, ...] | list[str]) -> str:
    return " or ".join(regions)

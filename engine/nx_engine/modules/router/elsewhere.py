"""The copies of released versions at other places, such as Amazon or a cluster (SRV-9, #145).

`serving` has their addresses. A policy and an agent name such a copy with ``copy:<ID>``. The way
to it begins on this computer, where the guardrails read the texts. But then the texts go to the
region of the copy, and the hours there cost money. So it never counts as a model on this computer.
"""

from __future__ import annotations

from collections.abc import Iterable

from nx_engine.contracts.router import LOCAL_REGION
from nx_engine.contracts.serving import OutsideCopy
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.modules.router.parts import Parts

COPY = "copy:"
#: For the ledger, when the copy was removed before its last request was written down there.
REMOVED_PATH = "own_gpu:removed-copy"


def copies(parts: Parts, line_id: str | None = None) -> dict[str, OutsideCopy]:
    """By the name that a policy uses."""
    try:
        found = parts.serving.outside_copies(line_id=line_id)
    except ModuleNotAvailableError:
        return {}  # This version of the app starts no model servers.
    return {f"{COPY}{copy.id}": copy for copy in found}


def region_of(copy: OutsideCopy) -> str | None:
    """Where its texts go. A person enters the region of a cluster, and no word may turn it into
    this computer, because that passes every limit on the region."""
    region = copy.region.strip()
    return None if region.lower() in ("", LOCAL_REGION) else region


def paths_of(parts: Parts, target_ids: Iterable[str | None]) -> dict[str, str]:
    """The ways of paying for those of these models that are copies."""
    names = {name for name in target_ids if name is not None and name.startswith(COPY)}
    known = copies(parts) if names else {}
    return {name: known[name].price_path if name in known else REMOVED_PATH for name in names}

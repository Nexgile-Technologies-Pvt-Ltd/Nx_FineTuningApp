"""The shares of the business units, as queues of Kueue.

Each unit has a ClusterQueue with its GPUs as the quota. All of them are in one Cohort, so a
unit can use what the others leave free, and gives it back when they need it. GPUs that belong
to nobody are the quota of the Cohort itself.

What Kueue does with this, seen with version 0.21.2 (docs/decisions/E15.9.md):

- `reclaimWithinCohort: Any`: a unit that has not used up its share gets its GPUs back at once.
- `withinClusterQueue: LowerPriority`: an urgent run interrupts a normal one of the same unit.
- `StrictFIFO`: a large run at the head of the queue is not passed by small ones for ever.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from nx_engine.contracts.compute import RunPriority
from nx_engine.modules.compute.cluster.kube import Thing
from nx_engine.modules.compute.cluster.settings import ClusterSettings

VERSION = "kueue.x-k8s.io/v1beta2"
QUEUE_LABEL = "kueue.x-k8s.io/queue-name"
PRIORITY_LABEL = "kueue.x-k8s.io/priority-class"
OWNER_LABEL = "nx-finetuning/installation"

PROTECTED = "protected"
"""The class of a run that was interrupted three times. It has it only while it works: a run
that waits with this class would interrupt others."""
VALUES = {
    RunPriority.LOW.value: 100,
    RunPriority.NORMAL.value: 1_000,
    RunPriority.URGENT.value: 10_000,
    PROTECTED: 20_000,
}

NO_UNIT = "No business unit"
"""For a run whose project cannot be found."""


def unit_key(unit: str) -> str:
    """“Claims” and “claims ” are the same unit: people type it into each project."""
    return " ".join(unit.split()).casefold()


@dataclass(frozen=True, slots=True, kw_only=True)
class Share:
    """What a queue gets now."""

    gpus: int
    is_held: bool = False
    """No new run starts from it, because the unit still uses more than its new share."""


def settle(
    wanted: Mapping[str, int],
    now: Mapping[str, Share],
    in_use: Mapping[str, int],
    capacity: int,
) -> dict[str, Share]:
    """The next step from the shares as they are to those that somebody wants.

    A share that is lowered below its use stays as large as its use until runs end. Otherwise
    Kueue would interrupt them for the units that get more. The others get the difference only
    when it is free, so that never more GPUs are promised than there are."""
    shares: dict[str, Share] = {}
    for unit, gpus in wanted.items():
        before = now.get(unit, Share(gpus=0)).gpus
        still_used = min(before, in_use.get(unit, 0))
        shares[unit] = Share(gpus=min(before, max(gpus, still_used)), is_held=still_used > gpus)
    # The administrator may promise more than there is, for example before new servers arrive.
    free = max(capacity, sum(wanted.values())) - sum(share.gpus for share in shares.values())
    for unit, gpus in wanted.items():
        more = min(gpus - shares[unit].gpus, free)
        if more > 0:
            shares[unit] = Share(gpus=shares[unit].gpus + more)
            free -= more
    return shares


class Names:
    """Of everything that belongs to the whole cluster, so that installations stay apart."""

    def __init__(self, settings: ClusterSettings) -> None:
        self._settings = settings
        self.cohort = settings.prefix
        self.gpus = f"{settings.prefix}-gpus"
        self.others = f"{settings.prefix}-others"

    def queue(self, unit: str) -> str:
        """Readable for the administrator of the cluster, and different for each unit."""
        key = unit_key(unit)
        word = re.sub(r"[^a-z0-9]+", "-", key).strip("-")[:20].strip("-") or "unit"
        return f"{self.cohort}-{word}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"

    def priority(self, name: str) -> str:
        return f"{self.cohort}-{name}"


class Queues:
    """The objects for Kueue."""

    def __init__(self, settings: ClusterSettings) -> None:
        self._settings = settings
        self.names = Names(settings)

    def basics(self) -> Sequence[tuple[str, Thing]]:
        """What all queues need, each with the path of its kind."""
        found = [
            ("resourceflavors", self._thing("ResourceFlavor", name))
            for name in (self.names.gpus, self.names.others)
        ]
        for name, value in VALUES.items():
            thing = self._thing("WorkloadPriorityClass", self.names.priority(name))
            words = f"Runs of the fine-tuning app: {name}"
            found.append(
                ("workloadpriorityclasses", thing | {"value": value, "description": words})
            )
        return found

    def pool(self, gpus: int) -> Thing:
        """The GPUs that belong to no unit."""
        return self._thing("Cohort", self.names.cohort, {"resourceGroups": [self._gpus(gpus)]})

    def cluster_queue(self, unit: str, share: Share) -> Thing:
        spec = {
            "cohortName": self.names.cohort,
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": self._settings.namespace}
            },
            "queueingStrategy": "StrictFIFO",
            "stopPolicy": "Hold" if share.is_held else "None",
            "preemption": {
                "withinClusterQueue": "LowerPriority",
                "reclaimWithinCohort": "Any",
                "borrowWithinCohort": {"policy": "Never"},
            },
            "resourceGroups": [self._gpus(share.gpus), self._anything()],
        }
        thing = self._thing("ClusterQueue", self.names.queue(unit), spec)
        thing["metadata"]["annotations"] = {"nx-finetuning/unit": unit}
        return thing

    def local_queue(self, unit: str) -> Thing:
        name = self.names.queue(unit)
        return self._thing("LocalQueue", name, {"clusterQueue": name})

    def share_of(self, queue: Thing) -> Share:
        """What a ClusterQueue of ours says."""
        spec = queue["spec"]
        for group in spec.get("resourceGroups") or ():
            for flavor in group["flavors"]:
                if flavor["name"] == self.names.gpus:
                    quota = flavor["resources"][0]["nominalQuota"]
                    return Share(gpus=int(quota), is_held=spec.get("stopPolicy") == "Hold")
        return Share(gpus=0)

    def _gpus(self, gpus: int) -> Thing:
        resource = self._settings.gpu_resource
        return _group(self.names.gpus, {resource: str(gpus)})

    def _anything(self) -> Thing:
        """Kueue refuses a pod that asks for something its queue does not know. Only GPUs are
        shared out here, so there is enough of the rest."""
        return _group(self.names.others, {"cpu": "1M", "memory": "1Pi"})

    def _thing(self, kind: str, name: str, spec: Thing | None = None) -> Thing:
        labels = {OWNER_LABEL: self.names.cohort}
        thing: Thing = {
            "apiVersion": VERSION,
            "kind": kind,
            "metadata": {"name": name, "labels": labels},
        }
        return thing if spec is None else thing | {"spec": spec}


def _group(flavor: str, quotas: Mapping[str, str]) -> Thing:
    return {
        "coveredResources": list(quotas),
        "flavors": [
            {
                "name": flavor,
                "resources": [{"name": k, "nominalQuota": v} for k, v in quotas.items()],
            }
        ],
    }

"""What the installation says about the cluster. The Helm chart passes it as JSON in the
variable `NX_CLUSTER`. Without that variable there is no cluster."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from nx_engine.contracts.compute import ComputeError

VARIABLE = "NX_CLUSTER"
_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")

_Name = Annotated[str, Field(pattern=r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")]
_Size = Annotated[str, Field(pattern=r"^[1-9][0-9]*(\.[0-9]+)?[kMGTP]?i?$")]


class ClusterSettingsError(ComputeError):
    code = "compute.cluster_settings"
    next_step = "Ask the administrator of this server to correct the values under `cluster`."


class ClusterSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: _Name
    """Where the runs work. It should hold nothing else."""
    engine: Annotated[str, Field(pattern=r"^[^\s:/]+:[0-9]+$")]
    """How a pod in that namespace reaches this app, such as `nx-nx-server.nx.svc:8443`."""
    port: Annotated[int, Field(ge=0, le=65535)] = 8443
    """Where this app waits for the pods."""
    image: str
    """Any image with Python 3.9 or later. The training software comes from this app."""
    pull_secrets: tuple[str, ...] = ()
    software: Path | None = None
    """A file with the training software, for a server without a way outside. None: an
    administrator lets the app load it from the makers."""
    installation: str = "nx"
    """Two installations can share one cluster. Their queues have different names."""

    gpu_resource: str = "nvidia.com/gpu"
    gpus: Annotated[int, Field(ge=0)] | None = None
    """How many GPUs the runs may use in all. None: those that the servers have now."""
    gpu_name: str | None = None
    gpu_memory_gib: Annotated[float, Field(gt=0)] | None = None
    """Only when the servers have no labels of NVIDIA's GPU Feature Discovery."""
    node_selector: Mapping[str, str] = {}
    """To choose one kind of GPU, when the cluster has several."""
    tolerations: tuple[Mapping[str, Any], ...] = ()
    region: str | None = None
    """Where the GPU servers stand, such as `eu-central-1`. Only needed when they have no label
    `topology.kubernetes.io/region`, and the organisation keeps its data in chosen regions."""
    runtime_class: str | None = None
    cpu: Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]+)?m?$")] = "4"
    memory: _Size = "32Gi"
    disk: _Size = "200Gi"
    """For one run: the software, the base model, the rows and the checkpoints."""

    seconds_to_save: Annotated[int, Field(ge=30, le=3600)] = 300
    """How long an interrupted run has to save a checkpoint and send it here (proposed)."""
    seconds_until_lost: Annotated[int, Field(ge=10, le=3600)] = 60
    """How long a server of the cluster may be silent before its run starts elsewhere
    (proposed). Kubernetes itself needs about 40 seconds to notice."""

    api: str = "https://kubernetes.default.svc"
    token_file: Path = _ACCOUNT / "token"
    ca_file: Path = _ACCOUNT / "ca.crt"

    @property
    def prefix(self) -> str:
        """The first part of the names of everything that belongs to the whole cluster."""
        name = re.sub(r"[^a-z0-9]+", "-", self.installation.lower()).strip("-")[:30]
        return f"nx-{name}" if name and name != "nx" else "nx"


def read(environment: Mapping[str, str] | None = None) -> ClusterSettings | None:
    """None when this installation has no cluster. Raises ClusterSettingsError."""
    environment = os.environ if environment is None else environment
    given = environment.get(VARIABLE, "").strip()
    if not given:
        return None
    try:
        found = ClusterSettings.model_validate_json(given)
    except ValidationError as error:
        wrong = "; ".join(
            f"`{'.'.join(map(str, one['loc'])) or 'cluster'}`: {one['msg']}"
            for one in error.errors(include_url=False, include_input=False)
        )
        raise ClusterSettingsError(f"The settings of the cluster are not right. {wrong}.") from None
    installation = environment.get("NX_INSTALLATION", "").strip()
    if installation and "installation" not in found.model_fields_set:
        found = found.model_copy(update={"installation": installation})
    return found

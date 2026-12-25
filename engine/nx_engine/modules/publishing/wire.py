"""What the desktop and the server say to each other. They can have different versions: both ignore fields that they do
not know, so a new version may add some, and may not take any away."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field

from nx_engine.core.types import BigInt, ContractModel, Id

PART_BYTES = 8_000_000
"""The most that the server takes at once (proposed). It holds one part of each upload in memory."""
SMALLEST_PART = 500_000
"""An app behind a gateway that allows less than `PART_BYTES` halves its parts down to this. nginx allows 1 MB as it
is delivered: https://nginx.org/en/docs/http/ngx_http_core_module.html#client_max_body_size"""


class UsedModel(ContractModel):
    """A model that has shaped the version."""

    model_id: str = Field(max_length=300)
    name: str = Field(max_length=300)
    is_teacher: bool


class DecisionThere(ContractModel):
    """What somebody decided on the desktop."""

    what: str = Field(max_length=500)
    is_approved: bool
    reason: str = Field(max_length=5000)
    decided_by: str = Field(max_length=300)
    decided_at: datetime


class Announcement(ContractModel):
    """What the desktop wants to send. The server says whether it would take it, before the first byte comes."""

    app_version: str = Field(max_length=50)
    computer: str = Field(max_length=300)
    project_id: Id
    """On the server."""
    source_line_id: Id
    source_version_id: Id
    """On the desktop, like the line."""
    line_name: str = Field(max_length=300)
    number: int = Field(ge=1)
    models: list[UsedModel] = Field(max_length=100)
    has_rows: bool
    decisions: list[DecisionThere] = Field(default_factory=list, max_length=200)


class Welcome(ContractModel):
    """The server would take it."""

    line_id: Id | None
    """The line that already stands for this one. Without it, the desktop makes one."""
    warnings: list[str]


class NewArrival(ContractModel):
    """The announcement again, and what will come."""

    announcement: Announcement
    line_id: Id
    size_bytes: BigInt = Field(gt=0)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class ArrivalState(StrEnum):
    """Where an upload is."""

    RECEIVING = "receiving"
    CHECKING = "checking"
    TAKEN_IN = "taken_in"
    REFUSED = "refused"


class Arrival(ContractModel):
    """How far an upload is."""

    id: Id
    state: ArrivalState
    received_bytes: BigInt
    size_bytes: BigInt
    part_bytes: int
    line_id: Id
    version_id: Id | None
    notes: list[str]
    """What did not come in as it was, for example a dataset with other rows."""
    problem: str | None
    next_step: str | None


class ProjectThere(ContractModel):
    """A project of the server that this person may build in."""

    id: Id
    name: str
    business_unit: str

"""What the timeline answers. All days are whole days in UTC, as in `monitoring`."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field

from nx_engine.core.types import ContractModel, Id, Money, UtcDatetime


class ChangeKind(StrEnum):
    VERSION = "version"
    MOVE = "move"
    """Another share of the requests goes to a version."""
    POLICY = "policy"
    PRICE = "price"
    DOCUMENTS = "documents"
    MEASURE = "measure"
    """What the quality or the questions are compared with: the judge, the reference, the start."""


class LineChange(ContractModel):
    """Something that somebody or the app changed, from the activity log or the price book."""

    id: str
    at: UtcDatetime = Field(description="When it began to count.")
    kind: ChangeKind
    title: str
    detail: str | None = None
    reason: str | None = Field(default=None, description="What the person wrote.")
    by: str | None = None
    recorded_at: UtcDatetime | None = Field(
        default=None, description="Set when it was entered at another time than it counts from."
    )
    screen_path: str = Field(description="The page of the app that shows it.")
    screen_label: str
    version_id: str | None = None


class Nothing(ContractModel):
    """Why a panel has no numbers, and what helps."""

    reason: str
    next_step: str | None = None
    screen_path: str | None = None


class DataBegins(ContractModel):
    """Where the numbers of a panel begin, when that is after the start of the timeline."""

    at: UtcDatetime
    reason: str
    was_removed: bool = Field(description="Older numbers were there, and a rule removed them.")


class LineVersion(ContractModel):
    id: Id
    name: str
    number: int


class QualityDay(ContractModel):
    """How good the live answers of one version were, up to this day."""

    version_id: str
    since: UtcDatetime
    until: UtcDatetime = Field(description="Not included.")
    good: int
    size: int = Field(description="How many answers were scored.")
    not_scored: int
    rate: float | None = Field(description="Empty for a gap.")
    low: float | None
    high: float | None
    state: str
    reason: str
    group: int = Field(description="Only days of the same group can be compared.")


class DriftDay(ContractModel):
    """How far the questions moved away from those at the start."""

    since: UtcDatetime
    until: UtcDatetime = Field(description="Not included.")
    size: int = Field(description="How many requests were compared.")
    change: float | None = Field(
        description="The largest clear change of a share. 0 when no change is clear, empty for a gap."
    )
    state: str
    reason: str
    group: int


class VersionRequests(ContractModel):
    version_id: str | None
    requests: int


class TrafficDay(ContractModel):
    """Who answered the requests of the project on this day."""

    start: UtcDatetime
    end: UtcDatetime
    requests: int = Field(description="All requests of the project that a model got.")
    versions: list[VersionRequests] = Field(description="Those that this model line answered.")


class SavingsDay(ContractModel):
    start: UtcDatetime
    end: UtcDatetime
    requests: int
    compared: int = Field(description="The requests in the saving.")
    would_cost: Money | None
    did_cost: Money | None
    saving: Money | None = Field(description="Below zero when the baseline was cheaper.")


class Quality(ContractModel):
    days: list[QualityDay]
    begins: DataBegins | None = None
    nothing: Nothing | None = None


class Drift(ContractModel):
    days: list[DriftDay]
    begins: DataBegins | None = None
    nothing: Nothing | None = None


class TrafficShare(ContractModel):
    days: list[TrafficDay]
    begins: DataBegins | None = None
    nothing: Nothing | None = None


class Savings(ContractModel):
    days: list[SavingsDay]
    baseline: str | None = None
    notes: list[str] = Field(default_factory=list, description="What the saving leaves out.")
    begins: DataBegins | None = None
    nothing: Nothing | None = None


class Timeline(ContractModel):
    """Quality, drift, share of the traffic and net savings of one model line, day by day, and
    every change in that time."""

    line_id: Id
    line_name: str
    project_id: Id
    since: UtcDatetime
    until: UtcDatetime = Field(description="Now, or the end of the last day that was asked for.")
    whole_days_until: UtcDatetime = Field(description="The day after it is not over yet.")
    is_sample_data: bool
    versions: list[LineVersion] = Field(description="The oldest first.")
    quality: Quality
    drift: Drift
    traffic: TrafficShare
    savings: Savings
    changes: list[LineChange] = Field(description="The oldest first.")
    left_out_changes: bool = Field(description="There are more of one kind than fit here.")


PanelName = Literal["quality", "drift", "traffic", "savings"]

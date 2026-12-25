"""What is known about a model line in one month, before anything is worked out.

All amounts are in the currency of the baseline, in millionths of a micro-unit (picos).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from nx_engine.contracts.cost import Activity
from nx_engine.contracts.fit import CostBaseline

from ..finance.month import Month


@dataclass(slots=True)
class Use:
    """Some requests, and what they cost by the ledger."""

    requests: int = 0
    without_tokens: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    paid: Counter[str] = field(default_factory=Counter)
    without_price: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(slots=True)
class GpuUse:
    """The GPUs that answered. The seconds count each GPU."""

    seconds: int = 0
    free_seconds: int = 0
    """Seconds without a price. The ledger counts them as zero."""
    paid: Counter[str] = field(default_factory=Counter)
    open_entries: int = 0
    """Costs whose price nobody knows. They are in no sum."""


@dataclass(slots=True)
class DayFacts:
    """One day of a model line, in UTC."""

    day: date
    answered: Use = field(default_factory=Use)
    failed: Use = field(default_factory=Use)
    """They failed, or broke off in the middle of the answer."""
    instead: Use = field(default_factory=Use)
    """This line could not answer them, and another model did."""
    cached_unknown: int = 0
    """Requests of which nobody knows how much came from the cache."""
    token_costs: Counter[str] = field(default_factory=Counter)
    """What the ledger has for all requests of the line, tests too. By currency."""
    worked: GpuUse = field(default_factory=GpuUse)
    waited: GpuUse = field(default_factory=GpuUse)
    unmeasured: GpuUse = field(default_factory=GpuUse)
    open_requests: int = 0
    """Requests whose price nobody knows."""

    @property
    def open_entries(self) -> int:
        gpus = (self.worked, self.waited, self.unmeasured)
        return self.open_requests + sum(it.open_entries for it in gpus)


@dataclass(frozen=True, slots=True)
class Made:
    """What making the model cost in one month: training, examples or evaluation."""

    activity: Activity
    month: Month
    paid: Mapping[str, int]
    open_entries: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class LineFacts:
    line_id: str
    month: Month
    now: datetime
    baselines: Sequence[CostBaseline]
    """The newest first."""
    days: Mapping[date, DayFacts]
    made: Sequence[Made]
    spread_months: int
    traffic_known: bool = True
    own_gpus: bool = False
    """A tuned model of this line ran on GPUs that the app runs itself."""
    instead_not_listed: int = 0
    """Answers of other models that are too old to say why they were needed."""

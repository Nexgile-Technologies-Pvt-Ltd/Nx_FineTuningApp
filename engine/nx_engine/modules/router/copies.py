"""Hands the copies of the gateway to `traces` (TRC-1).

They hold what people wrote, with their personal data. So they go from the memory of the
gateway to `traces` and nowhere else: this module does not store, log or show them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from typing import Any, Literal

from nx_engine.contracts.traces import (
    CapturedRequest,
    ConsentSign,
    Delivery,
    LeftOut,
    NotGiven,
    Traces,
    Withdrawal,
)

type Capture = Literal["with_yes", "all"]


def capture_of(traces: Traces) -> Mapping[str, Capture]:
    """How each agent is captured. Without `traces` nobody is."""
    try:
        rules = traces.capture_rules()
    except Exception:  # The gateway must get its settings, whatever is wrong with `traces`.
        return {}
    return {agent: "with_yes" if rule.needs_yes else "all" for agent, rule in rules.items()}


def delivery_of(found: Mapping[str, Any]) -> Delivery:
    """What the gateway gave in one answer."""
    copies: Sequence[Mapping[str, Any]] = found["copies"]
    return Delivery(
        requests=[_request(copy) for copy in copies if "withdrawn" not in copy],
        withdrawals=[
            Withdrawal(**{name: value for name, value in copy.items() if name != "withdrawn"})
            for copy in copies
            if "withdrawn" in copy
        ],
        not_given=[
            NotGiven(
                agent_id=it["agent_id"],
                project_id=it["project_id"],
                reason=LeftOut(it["reason"]),
                at=datetime.combine(date.fromisoformat(it["day"]), time(), UTC),
                count=it["count"],
            )
            for it in found["not_given"]
        ],
    )


def _request(copy: Mapping[str, Any]) -> CapturedRequest:
    sign = copy["consent"]
    values = {
        **copy,
        "at": datetime.fromisoformat(copy["at"]),
        "consent": ConsentSign(sign) if sign is not None else None,
    }
    return CapturedRequest(**values)

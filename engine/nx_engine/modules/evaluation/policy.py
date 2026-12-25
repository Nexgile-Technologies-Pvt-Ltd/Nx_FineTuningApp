"""The rules that decide about a release, for one model line (EVL-7).

Every change makes a new version and needs a reason, because rules that become easier after
a failure must stay visible. A line where nobody changed anything has version 1.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from pydantic import TypeAdapter
from sqlalchemy import select

from nx_engine.contracts.evaluation import EvaluationError
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Audit, AuditCategory
from nx_engine.modules.evaluation.models import PolicyRow
from nx_engine.modules.evaluation.testsets import (
    ReasonNeededError,
    SessionFactory,
    one_line,
)

FLOOR = 0.80
"""The share of cases that has to pass in every category (proposed)."""
MARGIN = 0.05
"""How far behind the frontier model a version may be (proposed)."""
GENERAL_LIMIT = 0.05
"""How far general skills may drop against the model before tuning (proposed)."""
HIGHEST_FLOOR = 0.99
"""No number of cases can show that a model never fails."""

FIRST = "The rules that every model line starts with"


class GeneralMode(StrEnum):
    """What happens when tuning cost the model general skills."""

    BLOCK = "block"
    WARN = "warn"
    """The version can still be released, and everybody sees the warning."""
    OFF = "off"
    """For a narrow task that needs no general skills. Like every change, it needs a reason."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleasePolicy:
    test_set_id: str | None = None
    """The test set that decides. None is the first one of the line."""
    floor: float = FLOOR
    slice_floors: Mapping[str, float] = field(default_factory=dict)
    """Another floor for some categories. 0 means that the category does not decide."""
    margin: float | None = MARGIN
    """None turns the comparison with the frontier model off."""
    blind: bool = True
    """Whether the blind cases have to reach the floor on their own."""
    safety_floors: Mapping[str, float] = field(default_factory=dict)
    """Another floor for some groups of the safety cases."""
    general: GeneralMode = GeneralMode.WARN
    """A warning is the start (proposed), because many models are tuned for one narrow task."""
    general_limit: float = GENERAL_LIMIT
    latency_p95_ms: int | None = None
    cost_per_1000_cases_micros: int | None = None
    currency: str | None = None

    def floor_of(self, name: str) -> float:
        return self.slice_floors.get(name, self.floor)


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleasePolicyVersion:
    line_id: str
    number: int
    policy: ReleasePolicy
    reason: str
    created_at: datetime | None
    """None for the first version, which nobody made."""


class PolicyNotValidError(EvaluationError):
    code = "evaluation.policy_not_valid"
    status = 422
    next_step = "Correct the value, then save again."


class PolicyChangedError(EvaluationError):
    code = "evaluation.policy_changed"
    status = 409
    next_step = "Load the rules again, then make your change."


_POLICY: TypeAdapter[ReleasePolicy] = TypeAdapter(ReleasePolicy)


class Policies:
    def __init__(
        self,
        session: SessionFactory,
        audit: Audit,
        *,
        read: SessionFactory,
        projects: Projects,
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read = read
        self._audit = audit
        self._projects = projects
        self._clock = clock

    def current(self, line_id: str) -> ReleasePolicyVersion:
        return self.history(line_id, limit=1)[0]

    def history(self, line_id: str, *, limit: int = 100) -> Sequence[ReleasePolicyVersion]:
        """The newest first."""
        with self._read() as db:
            rows = db.scalars(
                select(PolicyRow)
                .where(PolicyRow.line_id == line_id)
                .order_by(PolicyRow.number.desc())
                .limit(limit)
            )
            found = [_version(row) for row in rows]
        if len(found) < limit:
            found.append(
                ReleasePolicyVersion(
                    line_id=line_id, number=1, policy=ReleasePolicy(), reason=FIRST, created_at=None
                )
            )
        return found

    def change(
        self, line_id: str, policy: ReleasePolicy, *, base_version: int, reason: str
    ) -> ReleasePolicyVersion:
        reason = reason.strip()
        if not reason:
            raise ReasonNeededError("A change of the rules needs a reason.")
        _check(policy)
        self._projects.require_writable(line_id)
        with self._session() as db:
            # Read inside the block that writes, so that two changes cannot both be next.
            newest = self.current(line_id)
            if newest.number != base_version:
                raise PolicyChangedError(
                    f"The rules have changed since you opened them. Version {newest.number} "
                    "is in use now."
                )
            row = PolicyRow(
                line_id=line_id,
                number=newest.number + 1,
                created_at=self._clock(),
                reason=reason,
                policy=_POLICY.dump_python(policy, mode="json"),
            )
            db.add(row)
            before = _POLICY.dump_python(newest.policy, mode="json")
            self._audit.record(
                "evaluation.policy_changed",
                "model_line",
                line_id,
                {
                    "version": row.number,
                    "reason": one_line(reason),
                    "changed": ", ".join(k for k, v in row.policy.items() if before.get(k) != v),
                },
                category=AuditCategory.TEST,
                session=db,
            )
            return _version(row)


def _version(row: PolicyRow) -> ReleasePolicyVersion:
    return ReleasePolicyVersion(
        line_id=row.line_id,
        number=row.number,
        policy=_POLICY.validate_python(row.policy),
        reason=row.reason,
        created_at=row.created_at,
    )


def _check(policy: ReleasePolicy) -> None:
    floors = {"every category": policy.floor}
    floors |= {f"“{name}”": floor for name, floor in policy.safety_floors.items()}
    for name, floor in floors.items():
        if not 0.01 <= floor <= HIGHEST_FLOOR:
            raise PolicyNotValidError(f"The floor for {name} has to be from 1% to 99%.")
    for name, floor in policy.slice_floors.items():
        if not 0 <= floor <= HIGHEST_FLOOR:
            raise PolicyNotValidError(f"The floor for “{name}” has to be from 0% to 99%.")
    if policy.margin is not None and not 0.01 <= policy.margin <= 1:
        raise PolicyNotValidError("The distance to the frontier model has to be 1 to 100 points.")
    if not 0 <= policy.general_limit <= 1:
        raise PolicyNotValidError("The limit for general skills has to be 0 to 100 points.")
    if policy.latency_p95_ms is not None and policy.latency_p95_ms < 1:
        raise PolicyNotValidError("The limit for the time of an answer has to be above 0.")
    cost = policy.cost_per_1000_cases_micros
    if cost is not None and (cost < 1 or not policy.currency):
        raise PolicyNotValidError("The limit for the cost needs an amount above 0 and a currency.")

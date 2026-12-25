"""Whether the questions of today are still like those of the exam (RTR-15).

The log says for each request which model the router model wanted, and if it knew such
questions. When that differs a lot from the cases of its exam, the exam says little about the
requests of today. Then the screen suggests a new check.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.modules.router.decision_log import ROUTER_MODEL
from nx_engine.modules.router.learned_exam import Compared
from nx_engine.modules.router.log_queries import IS_REQUEST
from nx_engine.modules.router.models import DecisionRow

#: The newest requests of a task that are looked at (proposed).
NEWEST = 1_000
#: With fewer, a share says little (proposed).
LEAST_REQUESTS = 100
#: So much more often it does not know the questions, or is not sure, than in its exam
#: (proposed).
MORE_UNKNOWN = 0.10
#: So much more or less often it wants a model (proposed).
OTHER_SHARE = 0.20
#: One side, with 95% certainty.
_Z = 1.645


class ChangeOfUse(StrEnum):
    UNKNOWN_QUESTIONS = "unknown_questions"
    NOT_SURE = "not_sure"
    OTHER_MODELS = "other_models"


@dataclass(frozen=True, slots=True, kw_only=True)
class UseChange:
    kind: ChangeOfUse
    target_id: str | None
    """Only for OTHER_MODELS."""
    now: float
    in_exam: float


@dataclass(frozen=True, slots=True, kw_only=True)
class Use:
    """The newest requests that a router model has read since it is on."""

    requests: int
    decided: float
    familiar: float
    wanted: Mapping[str, float]
    changes: tuple[UseChange, ...]
    """Large and certain differences. Empty also when there are too few requests."""


def use_of(
    session: Session, learned_id: str, task: str, since: datetime, exams: Sequence[Compared]
) -> Use:
    query = (
        select(DecisionRow.details)
        .where(
            DecisionRow.task == task,
            DecisionRow.at >= since,
            DecisionRow.is_test.is_(False),
            IS_REQUEST,
        )
        .order_by(DecisionRow.position.desc())
        .limit(NEWEST)
    )
    said = [json.loads(details).get(ROUTER_MODEL) for details in session.scalars(query)]
    return measure_use([s for s in said if s is not None and s["learned_id"] == learned_id], exams)


def measure_use(said: Sequence[Mapping[str, Any]], exams: Sequence[Compared]) -> Use:
    count = len(said)
    wanted = Counter(one["target_id"] for one in said)
    use = Use(
        requests=count,
        decided=sum(one["decided"] for one in said) / count if count else 0,
        familiar=sum(one["is_familiar"] for one in said) / count if count else 0,
        wanted={name: found / count for name, found in wanted.items()},
        changes=(),
    )
    if count < LEAST_REQUESTS or not exams:
        return use
    # Hard limits leave some requests fewer models. The exam with the most models is the usual
    # one, and a request that had fewer to choose from is compared with it, too.
    exam = max(exams, key=lambda one: len(one.target_ids))
    changes = []
    for kind, now, before in (
        (ChangeOfUse.UNKNOWN_QUESTIONS, 1 - use.familiar, 1 - exam.familiar),
        (ChangeOfUse.NOT_SURE, 1 - use.decided, 1 - exam.decided),
    ):
        if _at_least(now, count) > before + MORE_UNKNOWN:
            changes.append(UseChange(kind=kind, target_id=None, now=now, in_exam=before))
            break  # Who does not know the questions is never sure, so one of them says it.
    for name in exam.target_ids:
        now, before = use.wanted.get(name, 0.0), exam.wanted[name]
        if (
            _at_least(now, count) > before + OTHER_SHARE
            or 1 - _at_least(1 - now, count) < before - OTHER_SHARE
        ):
            changes.append(
                UseChange(kind=ChangeOfUse.OTHER_MODELS, target_id=name, now=now, in_exam=before)
            )
    return Use(
        requests=use.requests,
        decided=use.decided,
        familiar=use.familiar,
        wanted=use.wanted,
        changes=tuple(changes),
    )


def _at_least(share: float, count: int) -> float:
    """The lower end of the interval of Wilson."""
    z = _Z**2 / count
    middle = share + z / 2
    margin = math.sqrt(z * (share * (1 - share) + z / 4))
    return (middle - margin) / (1 + z)

"""Keeps the decision log at a size that a workspace can hold, and knows its gaps.

Entries that are older than the chosen time become sums for each hour: requests, tokens
and costs stay exact, and the single decisions go.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from nx_engine.contracts.router import RouterError
from nx_engine.contracts.security import AuditCategory
from nx_engine.core.sql import start_of_hour
from nx_engine.modules.router.log_queries import ADDED_UP, REQUESTS, WITHOUT_TOKENS
from nx_engine.modules.router.models import (
    GATEWAY_ROW,
    DecisionRow,
    ExplanationRow,
    GatewayRow,
    LogGapRow,
    LogHourRow,
)
from nx_engine.modules.router.parts import Parts

log = logging.getLogger(__name__)

DEFAULT_DAYS = 90
MIN_DAYS = 7
MAX_DAYS = 3650
#: Entries for each turn. Between two turns other writers get theirs (proposed).
GROUP = 10_000
MAX_GAPS = 20

_SAME = (
    "project_id",
    "agent_id",
    "key_id",
    "task",
    "unknown_task",
    "policy_version_id",
    "target_id",
    "line_id",
    "version_id",
    "kind",
    "result",
    "currency",
    "is_test",
    "rollout_id",
    "hard_case",
    "signal",
)


def forget_explanations(session: Session) -> None:
    """Many requests share one explanation. It goes with the last of them."""
    used = select(DecisionRow.explanation).distinct()
    session.execute(delete(ExplanationRow).where(ExplanationRow.digest.not_in(used)))


class LogDaysError(RouterError):
    code = "router.log_days_not_allowed"
    next_step = f"Choose a number from {MIN_DAYS} to {MAX_DAYS}, or keep every entry."


@dataclass(frozen=True, slots=True, kw_only=True)
class LogGap:
    since: datetime | None
    until: datetime
    lost: int | None
    """None: nobody knows if an entry is missing here."""
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LogState:
    days: int | None
    """Older entries are summarised. None keeps every entry."""
    oldest_at: datetime | None
    summarised_until: datetime | None
    """The end of the last hour that only exists as a sum."""
    gaps: tuple[LogGap, ...]
    """The newest first, at most 20."""


class LogHistory:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts

    def state(self) -> LogState:
        with self._parts.read_session() as session:
            gateway = session.get(GatewayRow, GATEWAY_ROW)
            newest = select(LogGapRow).order_by(LogGapRow.until.desc(), LogGapRow.id)
            gaps = session.scalars(newest.limit(MAX_GAPS)).all()
            last_hour = session.scalar(select(func.max(LogHourRow.at)))
            return LogState(
                days=gateway.log_days if gateway is not None else None,
                oldest_at=session.scalar(select(func.min(DecisionRow.at))),
                summarised_until=last_hour + timedelta(hours=1) if last_hour else None,
                gaps=tuple(
                    LogGap(since=g.since, until=g.until, lost=g.lost, reason=g.reason) for g in gaps
                ),
            )

    def change_days(self, days: int | None) -> None:
        if days is not None and not MIN_DAYS <= days <= MAX_DAYS:
            raise LogDaysError(f"The log cannot keep its entries for {days} days.")
        with self._parts.session() as session:
            row = session.get_one(GatewayRow, GATEWAY_ROW)
            before, row.log_days = row.log_days, days
            if before != days:
                self._record(session, "router.log_time_changed", {"days": days, "before": before})

    def summarise(self, *, may_go_on: Callable[[], bool] = lambda: True) -> int:
        """Sum up what is too old. Returns the number of entries that went."""
        with self._parts.read_session() as session:
            gateway = session.get(GatewayRow, GATEWAY_ROW)
        if gateway is None or gateway.log_days is None:
            return 0
        # Whole days, so that this has work to do once a day only.
        oldest = self._parts.clock().astimezone(UTC) - timedelta(days=gateway.log_days)
        limit = oldest.replace(hour=0, minute=0, second=0, microsecond=0)
        total = 0
        while may_go_on() and (gone := self._summarise_group(limit)):
            total += gone
        if total:
            with self._parts.session() as session:
                forget_explanations(session)
            log.info("Summarised %d old entries of the decision log", total)
        return total

    def _summarise_group(self, limit: datetime) -> int:
        with self._parts.session() as session:
            handed_over = session.get_one(GatewayRow, GATEWAY_ROW).ledger_position
            # An entry waits until the ledger has it. Otherwise its cost would be lost.
            too_old = (DecisionRow.at < limit) & (DecisionRow.position <= handed_over)
            # The database refuses the whole group when one entry in it is under a legal hold.
            if held := self._parts.security.retention.held_projects():
                too_old &= DecisionRow.project_id.not_in(held)
            old = select(DecisionRow.at).where(too_old).order_by(DecisionRow.at)
            last = session.scalar(old.offset(GROUP - 1).limit(1))
            chosen = too_old if last is None else too_old & (DecisionRow.at <= last)
            hour = start_of_hour(DecisionRow.at)
            columns = [getattr(DecisionRow, name) for name in _SAME]
            sums = (
                select(
                    hour,
                    *columns,
                    func.sum(REQUESTS),
                    func.sum(WITHOUT_TOKENS),
                    *(func.coalesce(func.sum(getattr(DecisionRow, name)), 0) for name in ADDED_UP),
                )
                .where(chosen)
                .group_by(hour, *columns)
            )
            names = ["at", *_SAME, "requests", "requests_without_tokens", *ADDED_UP]
            session.execute(insert(LogHourRow).from_select(names, sums))
            gone: int = session.execute(delete(DecisionRow).where(chosen)).rowcount  # type: ignore[attr-defined]
            if gone:
                self._record(
                    session,
                    "router.log_summarised",
                    {"entries": gone, "before": (last or limit).isoformat()},
                )
            return gone

    def _record(self, session: Session, action: str, details: dict[str, str | int | None]) -> None:
        self._parts.security.audit.record(
            action,
            "decision_log",
            "decision_log",
            details,
            category=AuditCategory.CHANGE,
            session=session,
        )

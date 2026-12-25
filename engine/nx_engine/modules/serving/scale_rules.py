"""What people have set for the number of servers of a model line, whether the budgets allow one
more, and who gets to know what happened (SRV-6)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa

from nx_engine.contracts.compute import Gpu, price_name
from nx_engine.contracts.cost import THIS_COMPUTER, Activity, Cost, CostScope
from nx_engine.contracts.pricing import Money, PriceStatus, Pricing
from nx_engine.contracts.projects import (
    LineEvent,
    Outcome,
    Projects,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.security import THE_APP, AuditCategory, Security
from nx_engine.contracts.serving import SCALING_TOPIC
from nx_engine.modules.serving.conversion import Sessions
from nx_engine.modules.serving.copies import Blocked, BlockedBy, Change, ChangeKind
from nx_engine.modules.serving.models import ScalingRow
from nx_engine.modules.serving.scaling import Wish, together

log = logging.getLogger(__name__)

SHORTEST, LONGEST = 100, 600_000
"""Milliseconds. A limit outside of this helps nobody."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ScalingSettings:
    """One server and no limit when nobody has set anything."""

    least: int = 1
    """Never less than one: a model that answers real users does not go to zero."""
    most: int = 1
    limit_ms: int | None = None
    changed_at: datetime | None = None
    changed_by: str | None = None

    @property
    def wish(self) -> Wish | None:
        if (self.least, self.most, self.limit_ms) == (1, 1, None):
            return None
        limit = self.limit_ms / 1000 if self.limit_ms is not None else None
        return Wish(least=self.least, most=self.most, limit_seconds=limit)


class ScaleRules:
    """Implements `copies.Rules`."""

    def __init__(
        self,
        session: Sessions,
        read_session: Sessions,
        *,
        projects: Callable[[], Projects],
        security: Callable[[], Security],
        cost: Callable[[], Cost],
        pricing: Callable[[], Pricing],
        publish: Callable[[str, dict[str, object]], None],
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read_session = read_session
        self._projects = projects
        self._security = security
        self._cost = cost
        self._pricing = pricing
        self._publish = publish
        self._clock = clock
        self._settings: dict[str, ScalingSettings] = {}
        """Asked several times a second, so it is not read from the database each time."""

    # --- the settings ---

    def open(self) -> None:
        with self._read_session() as session:
            self._settings = {
                row.line_id: _settings(row) for row in session.scalars(sa.select(ScalingRow))
            }

    def get(self, line_id: str) -> ScalingSettings:
        return self._settings.get(line_id, ScalingSettings())

    def save(self, line_id: str, wanted: ScalingSettings) -> ScalingSettings:
        security = self._security()
        project_id = self._projects().require_writable(line_id).project_id
        before = self.get(line_id)
        with self._session() as session:
            row = session.get(ScalingRow, line_id)
            if row is None:
                row = ScalingRow(line_id=line_id)
                session.add(row)
            row.least, row.most, row.limit_ms = wanted.least, wanted.most, wanted.limit_ms
            row.changed_at = self._clock()
            row.changed_by = security.identity.current().name
            security.audit.record(
                "serving.scaling_changed",
                "model_line",
                line_id,
                {
                    "least_before": before.least,
                    "least": wanted.least,
                    "most_before": before.most,
                    "most": wanted.most,
                    "limit_ms_before": before.limit_ms,
                    "limit_ms": wanted.limit_ms,
                },
                project_id=project_id,
                session=session,
            )
            saved = _settings(row)
        self._settings[line_id] = saved
        return saved

    def wish(self, line_ids: Sequence[str]) -> Wish | None:
        found = (self._settings.get(line_id) for line_id in line_ids)
        return together(wish for it in found if it and (wish := it.wish))

    # --- money ---

    def gpu_name(self, gpu: Gpu) -> str:
        """As in the price book, which may have it under its full name or under a short one."""
        full = self._pricing().gpu_price(gpu.name, THIS_COMPUTER, self._clock())
        return gpu.name if full.price is not None else price_name(gpu)

    def may_spend(self, line_ids: Sequence[str], gpu: Gpu) -> Blocked | None:
        """Each line has to be able to pay for an hour, because the ledger splits it later."""
        try:
            amount = self._hour_of(gpu)
            for line_id in line_ids:
                scope = CostScope(
                    activity=Activity.SERVING,
                    project_id=self._projects().get_line(line_id).project_id,
                    line_id=line_id,
                )
                decision = self._cost().check_budget(scope, amount)
                if not decision.allowed:
                    return Blocked(
                        by=BlockedBy.BUDGET,
                        reason=f"The budget does not allow one more GPU. {decision.reason}".strip(),
                        next_step=decision.next_step or "Look at the budgets of this project.",
                    )
        except Exception:  # The server that is there has to go on, whatever is wrong here.
            log.exception("Nobody knows whether a budget allows a GPU.")
            return Blocked(
                by=BlockedBy.BUDGET,
                reason="The budget could not be checked, so there is no further server.",
                next_step="Look at the budgets of this project.",
            )
        return None

    def _hour_of(self, gpu: Gpu) -> Money | None:
        """A GPU of the user's own that nobody has given a price costs nothing in the ledger."""
        found = self._pricing().gpu_price(self.gpu_name(gpu), THIS_COMPUTER, self._clock())
        if found.price is not None:
            return found.price.hourly
        return Money.zero("USD") if found.status is PriceStatus.UNKNOWN else None

    # --- people ---

    def happened(self, line_ids: Sequence[str], change: Change) -> None:
        for line_id in line_ids:
            try:
                self._tell(line_id, change)
            except Exception:  # As above.
                log.exception("A change in the number of servers is not in the log of its line.")

    def _tell(self, line_id: str, change: Change) -> None:
        project_id = self._projects().get_line(line_id).project_id
        blocked = change.blocked
        details: dict[str, str | int | None] = {
            "change": change.kind.value,
            "servers": change.servers,
            "gpu": change.gpu,
            "blocked_by": blocked.by.value if blocked else None,
        }
        self._security().audit.record(
            "serving.scaled",
            "model_line",
            line_id,
            details,
            project_id=project_id,
            actor=THE_APP,
            category=AuditCategory.SYSTEM,
        )
        self._projects().log(
            line_id,
            LineEvent(
                stage=Stage.SERVE,
                summary=_summary(change),
                trigger=Trigger(kind=TriggerKind.API, name=THE_APP.name),
                outcome=Outcome.FAILED if blocked else Outcome.INFO,
                reason=" ".join(
                    part
                    for part in (
                        change.why,
                        *((blocked.reason, blocked.next_step) if blocked else ()),
                    )
                    if part
                )
                or None,
            ),
        )
        self._publish(
            SCALING_TOPIC,
            {
                "line_id": line_id,
                "project_id": project_id,
                "state": change.kind.value,
                "blocked_by": blocked.by.value if blocked else None,
                "servers": change.servers,
            },
        )


def _summary(change: Change) -> str:
    now = "1 server answers" if change.servers == 1 else f"{change.servers} servers answer"
    match change.kind:
        case ChangeKind.ADDED:
            return f"The model runs on one more GPU. {now} now."
        case ChangeKind.REMOVED:
            return f"The model needs one GPU less. {now} now."
        case ChangeKind.LOST:
            return f"A server of the model stopped by itself. {now} now."
        case ChangeKind.BLOCKED:
            return "The model needs one more server and cannot get it."
        case ChangeKind.ENOUGH:
            return f"The model keeps up again. {now} now."


def _settings(row: ScalingRow) -> ScalingSettings:
    return ScalingSettings(
        least=row.least,
        most=row.most,
        limit_ms=row.limit_ms,
        changed_at=row.changed_at,
        changed_by=row.changed_by,
    )

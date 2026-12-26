"""What each request used goes to the ledger of `cost`, and the amount comes back from it.

The router works out no cost itself. So a day in the decision log costs exactly what the
ledger says, also after somebody corrected a price or an amount.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from typing import Any, NamedTuple

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    CostEntry,
    CostError,
    CostFilter,
    CostScope,
    CostSource,
    LedgerEntry,
    SourceKind,
)
from nx_engine.contracts.pricing import Money, PricingError, TokenUsage
from nx_engine.modules.router.elsewhere import paths_of
from nx_engine.modules.router.log_sums import put_back, take_out
from nx_engine.modules.router.models import (
    GATEWAY_ROW,
    DecisionRow,
    GatewayRow,
    ShadowAnswerRow,
    TargetRow,
)
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.shadow_store import job_of

log = logging.getLogger(__name__)

GROUP = 200


class _Ways(NamedTuple):
    """How the models of some entries are paid, also of those that were removed since then."""

    outside: dict[str, TargetRow]
    copies: dict[str, str]


class LedgerLink:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts
        self._lock = threading.Lock()
        self._counted: tuple[str | None, int] | None = None

    def waiting(self) -> int:
        """The entries of the log that the ledger does not know yet."""
        with self._parts.read_session() as session:
            gateway = session.get(GatewayRow, GATEWAY_ROW)
            last = session.scalar(select(func.max(DecisionRow.position))) or 0
        return max(0, last - gateway.ledger_position) if gateway is not None else 0

    def counted(self) -> tuple[str | None, int]:
        """The start of the gateway, and the number of its last entry, that the ledger knows
        for sure. After a new start of the engine it can be unknown for a moment."""
        return self._counted or self._last_stored(only_when_counted=True)

    def _last_stored(self, *, only_when_counted: bool = False) -> tuple[str | None, int]:
        with self._parts.read_session() as session:
            gateway = session.get(GatewayRow, GATEWAY_ROW)
            if gateway is None:
                return None, 0
            if only_when_counted:
                last = session.scalar(select(func.max(DecisionRow.position))) or 0
                open_shadows = select(ShadowAnswerRow.id).where(~ShadowAnswerRow.is_booked)
                if last > gateway.ledger_position or session.scalar(open_shadows.limit(1)):
                    return None, 0
            return gateway.log_instance, gateway.log_number

    def catch_up(self) -> None:
        """Safe at any time, also after a crash: the ledger counts the ID of a request once.
        Corrections come second, because each of them adds to the first amount."""
        with self._lock:
            stored = self._last_stored()
            while self._hand_over():
                pass
            while self._hand_over_shadows():
                pass
            self._counted = stored
            while self._take_corrections():
                pass

    # To the ledger

    def _hand_over(self) -> bool:
        """One group of requests. True when there may be more."""
        with self._parts.read_session() as session:
            gateway = session.get(GatewayRow, GATEWAY_ROW)
            if gateway is None:
                return False
            rows = session.scalars(
                select(DecisionRow)
                .where(DecisionRow.position > gateway.ledger_position)
                .order_by(DecisionRow.position)
                .limit(GROUP)
            ).all()
            ways = self._ways_of(session, rows)
        done: list[dict[str, Any]] = []
        failure: Exception | None = None
        for row in rows:
            try:
                known = self._record(row, ways)
            except Exception as error:
                failure = error
                break
            amount = known.amount if known is not None else None
            price_id = known.price_id if known is not None else None
            done.append({"position": row.position} | _columns(amount, price_id))
        if done:
            with self._parts.session() as session:
                session.execute(update(DecisionRow), done)
                session.get_one(GatewayRow, GATEWAY_ROW).ledger_position = done[-1]["position"]
        if failure is not None:
            # The rest waits. Nothing is lost while the ledger cannot be reached.
            raise failure
        return len(rows) == GROUP

    def _record(self, row: DecisionRow, ways: _Ways) -> LedgerEntry | None:
        scope = CostScope(
            activity=Activity.SERVING,
            project_id=row.project_id or None,
            line_id=row.line_id,
            agent_id=row.agent_id,
        )
        return self._book(row, ways, scope, CostSource(SourceKind.REQUEST, row.id))

    def _book(
        self,
        row: DecisionRow | ShadowAnswerRow,
        ways: _Ways,
        scope: CostScope,
        source: CostSource,
    ) -> LedgerEntry | None:
        if row.target_id is None or row.input_tokens is None or row.output_tokens is None:
            return None  # no model used anything, or nobody knows how much
        model, elsewhere = ways.outside.get(row.target_id), ways.copies.get(row.target_id)
        item, path = what_and_how(row.target_id, row.version_id, model, elsewhere)
        cached = row.cached_input_tokens
        try:
            entry = CostEntry(
                key=row.id,
                occurred_at=row.at,
                scope=scope,
                source=source,
                item=item,
                path=path,
                usage=TokenUsage(
                    row.input_tokens,
                    row.output_tokens,
                    min(cached, row.input_tokens) if cached is not None else None,
                ),
                usage_estimated=row.usage_estimated,
            )
            return self._parts.cost.record(entry).entry
        except (CostError, PricingError) as error:
            # A refusal stays one, so the entry must not hold up all others.
            log.error("The ledger refused the answer %s: %s", row.id, error.code)
            return None

    def _hand_over_shadows(self) -> bool:
        """The answers that nobody got. Their requests come first, so that the cost of the real
        answer is known here."""
        with self._parts.read_session() as session:
            rows = session.scalars(
                select(ShadowAnswerRow)
                .where(~ShadowAnswerRow.is_booked)
                .order_by(ShadowAnswerRow.at)
                .limit(GROUP)
            ).all()
            ways = self._ways_of(session, rows)
            wanted = [row.request_id for row in rows]
            found = session.scalars(select(DecisionRow).where(DecisionRow.id.in_(wanted)))
            real = {row.id: row for row in found}
        done: list[dict[str, Any]] = []
        failure: Exception | None = None
        for row in rows:
            try:
                known = self._record_shadow(row, ways)
            except Exception as error:
                failure = error
                break
            its = _columns(known.amount if known is not None else None, None)
            request = real.get(row.request_id)
            names = ("cost_micros", "cost_picos", "currency")
            done.append(
                {"id": row.id, "is_booked": True}
                | {name: its[name] for name in names}
                | {f"real_{name}": getattr(request, name, None) for name in names}
            )
        if done:
            with self._parts.session() as session:
                session.execute(update(ShadowAnswerRow), done)
        if failure is not None:
            raise failure
        return len(rows) == GROUP

    def _record_shadow(self, row: ShadowAnswerRow, ways: _Ways) -> LedgerEntry | None:
        """No work for an agent, so it is a cost of testing, and no saving counts it."""
        scope = CostScope(
            activity=Activity.EVALUATION,
            project_id=row.project_id or None,
            line_id=row.line_id,
            job_id=job_of(row.shadow_id),
        )
        return self._book(row, ways, scope, CostSource(SourceKind.JOB, job_of(row.shadow_id)))

    def _ways_of(
        self, session: Session, rows: Sequence[DecisionRow] | Sequence[ShadowAnswerRow]
    ) -> _Ways:
        wanted = {row.target_id for row in rows if row.target_id is not None}
        found = session.scalars(select(TargetRow).where(TargetRow.id.in_(wanted)))
        return _Ways({row.id: row for row in found}, paths_of(self._parts, wanted))

    # From the ledger

    def _take_corrections(self) -> bool:
        """The price became known later, or somebody corrected it or the amount."""
        with self._parts.read_session() as session:
            gateway = session.get(GatewayRow, GATEWAY_ROW)
            if gateway is None:
                return False
            cursor, seen = gateway.ledger_cursor, gateway.ledger_sequence
        page = self._parts.cost.entries(
            CostFilter(activity=Activity.SERVING), cursor=cursor, limit=GROUP
        )
        fresh = [entry for entry in page.items if entry.sequence > seen]
        if fresh:
            with self._parts.session() as session:
                for entry in fresh:
                    if entry.corrects and entry.entry.source.kind is SourceKind.REQUEST:
                        _correct(session, entry)
                gateway = session.get_one(GatewayRow, GATEWAY_ROW)
                gateway.ledger_cursor = page.next_cursor or cursor
                gateway.ledger_sequence = fresh[-1].sequence
        return page.next_cursor is not None


def what_and_how(
    target_id: str, version_id: str | None, model: TargetRow | None, elsewhere: str | None
) -> tuple[str | None, str | None]:
    """The model and the way of paying, as in the price book. Without a way, the ledger
    keeps the entry as one whose price is unknown. ``elsewhere`` is the way of a copy, see
    ``elsewhere.paths_of``."""
    if version_id is not None:
        # A tuned version. Its GPU hours are what costs money, and `serving` writes them down.
        return version_id, elsewhere or THIS_COMPUTER
    return (model.model_id, model.price_path) if model is not None else (target_id, None)


def _correct(session: Session, correction: LedgerEntry) -> None:
    row = session.scalar(select(DecisionRow).where(DecisionRow.id == correction.entry.source.id))
    if row is None or correction.amount is None:
        return
    amount = correction.amount
    if row.cost_micros is not None and row.currency is not None:
        before = Money(row.cost_micros, row.currency, row.cost_picos or 0)
        # A free request has no real currency.
        amount = before + amount if before.total_picos else amount
    this = DecisionRow.position == row.position
    take_out(session, this)
    for name, value in _columns(amount, correction.price_id or row.price_id).items():
        setattr(row, name, value)
    put_back(session, this)


def _columns(amount: Money | None, price_id: str | None) -> dict[str, Any]:
    return {
        "cost_micros": amount.micros if amount is not None else None,
        "cost_picos": amount.picos if amount is not None else None,
        "currency": amount.currency if amount is not None else None,
        "price_id": price_id,
    }

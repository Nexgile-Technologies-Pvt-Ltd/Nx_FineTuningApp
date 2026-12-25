"""What the work costs today, frozen with its date (FIT-7).

A saving is only worth something against a number that nobody can move later. So a baseline never
changes. When the task changes, somebody adds a newer one and says why.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pydantic import Field
from sqlalchemy import func, select

from nx_engine.contracts.catalogue import Catalogue, CatalogueError
from nx_engine.contracts.fit import BASELINE_FROZEN, CostBaseline, FitError
from nx_engine.contracts.pricing import Money as Amount
from nx_engine.contracts.pricing import Pricing, TokenMix, round_half_even
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Identity, Security
from nx_engine.core import db, events
from nx_engine.core.types import BigInt, ContractModel, Money

from ..estimate.inputs import FitReplacedModel
from ..estimate.payback import MILLION
from ..estimate.result import FitPrice
from ..estimate.service import EstimateService
from ..models import BaselineRow


class FitBaselineContent(ContractModel):
    """The inputs and the result of a baseline."""

    replaces: FitReplacedModel
    currency: str
    input_micros: BigInt = Field(description="For 1M tokens, like the next two.")
    cached_input_micros: BigInt | None = Field(
        description="Empty: no price for cached input was known, so it counts at the full rate."
    )
    output_micros: BigInt
    price: FitPrice = Field(description="The price of the mix of tokens, with its source and date.")
    volume: BigInt = Field(description="Input and output tokens a month.")
    volume_note: str
    input_share: Decimal
    cached_share_of_input: Decimal
    typical_input_tokens: int | None
    cost_per_month: Money
    estimate_id: str = Field(description="The estimate that the volume and the mix come from.")


@dataclass(frozen=True, slots=True, kw_only=True)
class Frozen:
    """A baseline with what has to be said about it today."""

    baseline: CostBaseline
    content: FitBaselineContent
    notes: tuple[str, ...]


class BaselineService:
    def __init__(
        self,
        *,
        projects: Projects,
        pricing: Pricing,
        catalogue: Catalogue,
        security: Security,
        estimates: EstimateService,
        now: Callable[[], datetime],
        new_id: Callable[[], str],
    ) -> None:
        self._projects = projects
        self._pricing = pricing
        self._catalogue = catalogue
        self._audit = security.audit
        self._identity: Identity = security.identity
        self._estimates = estimates
        self._now = now
        self._new_id = new_id

    def propose(self, line_id: str) -> FitBaselineContent:
        """What would be frozen now: the volume of the newest estimate at the prices of today."""
        self._projects.get_line(line_id)
        estimate = self._estimates.latest(line_id)
        if estimate is None:
            raise FitError(
                "baseline_needs_estimate",
                "A baseline takes its volume and its model from an estimate, and this model line has "
                "none.",
                "Save an estimate on the tab “Cost and payback” first.",
                status=409,
            )
        inputs, now = estimate.inputs, self._now()
        if inputs.volume is None or inputs.replaces is None:
            missing = (
                "the volume" if inputs.volume is None else "the model that does the work today"
            )
            raise FitError(
                "baseline_incomplete",
                f"The estimate does not say {missing}.",
                "Add it on the tab “Cost and payback”, and save the estimate again.",
                status=409,
            )
        mix = TokenMix(
            inputs.input_share,
            1 - inputs.input_share,
            inputs.cached_share_of_input,
            inputs.typical_input_tokens,
        )
        replaces = inputs.replaces
        answer, blended = self._pricing.blended(replaces.model, replaces.path, now, mix)
        shown = self._estimates.calculator.replaced(inputs, now)
        if blended is None or shown is None:
            raise FitError("baseline_incomplete", answer.reason, answer.next_step, status=409)
        cost = round_half_even(blended.exact_micros * inputs.volume / MILLION)
        return FitBaselineContent(
            replaces=replaces,
            currency=blended.currency,
            input_micros=blended.rates.input_micros,
            cached_input_micros=blended.rates.cached_input_micros,
            output_micros=blended.rates.output_micros,
            price=shown,
            volume=inputs.volume,
            volume_note=inputs.volume_note or "It was entered by hand",
            input_share=inputs.input_share,
            cached_share_of_input=inputs.cached_share_of_input,
            typical_input_tokens=inputs.typical_input_tokens,
            cost_per_month=Money(amount_micros=cost, currency=blended.currency),
            estimate_id=estimate.id or "",
        )

    def freeze(self, line_id: str, reason: str) -> Frozen:
        """Save what `propose` shows. From the second one on it needs a reason."""
        line = self._projects.require_writable(line_id)
        content, reason = self.propose(line_id), reason.strip()
        with db.session() as session:
            last = session.scalar(
                select(func.max(BaselineRow.number)).where(BaselineRow.line_id == line_id)
            )
            if last is not None and not reason:
                raise FitError(
                    "baseline_reason_needed",
                    "This model line has a baseline. A newer one needs a reason, because the savings "
                    "are measured against it from now on.",
                    "Write what has changed about the task.",
                )
            row = BaselineRow(
                id=self._new_id(),
                project_id=line.project_id,
                line_id=line_id,
                number=(last or 0) + 1,
                frozen_at=self._now(),
                frozen_by=self._identity.current().name,
                reason=reason,
                content=content.model_dump(mode="json"),
            )
            session.add(row)
            self._audit.record(
                "fit.baseline_frozen",
                "fit_baseline",
                row.id,
                {
                    "line_id": line_id,
                    "number": row.number,
                    "model": content.replaces.model,
                    "volume": content.volume,
                    "cost_per_month_micros": content.cost_per_month.amount_micros,
                    "currency": content.currency,
                    "reason": reason[:300],
                },
                project_id=line.project_id,
                session=session,
            )
            session.flush()
            events.publish(BASELINE_FROZEN, {"line_id": line_id, "baseline_id": row.id})
        return self._read(row)

    def of_line(self, line_id: str) -> Sequence[Frozen]:
        """The newest first."""
        return [self._read(row) for row in self._rows(line_id)]

    def contracts(self, line_id: str) -> tuple[CostBaseline, ...]:
        """The same for the other modules."""
        return tuple(_contract(row, _content_of(row)) for row in self._rows(line_id))

    @staticmethod
    def _rows(line_id: str) -> Sequence[BaselineRow]:
        query = select(BaselineRow).where(BaselineRow.line_id == line_id)
        with db.read_session() as session:
            return session.scalars(query.order_by(BaselineRow.number.desc())).all()

    def _read(self, row: BaselineRow) -> Frozen:
        content = _content_of(row)
        return Frozen(
            baseline=_contract(row, content), content=content, notes=tuple(self._notes(content))
        )

    def _notes(self, content: FitBaselineContent) -> list[str]:
        """What is different today. The baseline itself stays as it is, and it goes on to count."""
        model, now = content.replaces.model, self._now()
        notes = []
        try:
            ends = self._catalogue.get_model(model).retires_on.value
        except CatalogueError:
            ends = None
        if ends is not None and ends <= now.date():
            notes.append(
                f"The provider ended {model} on {ends}. The baseline still counts: it says what the "
                "work cost before."
            )
        answer = self._pricing.price(model, content.replaces.path, now)
        if answer.price is None:
            notes.append(
                f"The price book has no price for {model} today. The baseline keeps the price of its "
                "day."
            )
        elif answer.price.id != content.price.price_id:
            notes.append(
                f"The price of {model} has changed since then. The baseline keeps the price of its day."
            )
        return notes


def _content_of(row: BaselineRow) -> FitBaselineContent:
    return FitBaselineContent.model_validate(row.content)


def _contract(row: BaselineRow, content: FitBaselineContent) -> CostBaseline:
    price, cost = content.price, content.cost_per_month
    if price.price_id is None or price.read_on is None:
        raise ValueError(f"the baseline {row.id} has no price")
    return CostBaseline(
        id=row.id,
        line_id=row.line_id,
        number=row.number,
        frozen_at=row.frozen_at,
        frozen_by=row.frozen_by,
        reason=row.reason,
        model=content.replaces.model,
        path=content.replaces.path,
        currency=content.currency,
        input_micros=content.input_micros,
        cached_input_micros=content.cached_input_micros,
        output_micros=content.output_micros,
        price_id=price.price_id,
        source_url=price.source_url,
        read_on=price.read_on,
        tokens_per_month=content.volume,
        input_share=content.input_share,
        cached_share_of_input=content.cached_share_of_input,
        volume_note=content.volume_note,
        cost_per_month=Amount(cost.amount_micros, cost.currency),
    )

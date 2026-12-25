"""How an entry of the ledger looks on the screen."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.contracts.cost import Activity, Basis, BudgetScope, LedgerEntry, SourceKind
from nx_engine.contracts.pricing import GpuUsage, TokenUsage
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry
from nx_engine.core.types import BigInt, ContractModel, Id, Money, UtcDatetime

from .names import CostOwner, names


class CostEntryView(ContractModel):
    """One line of the ledger. It never changes."""

    id: Id
    recorded_at: UtcDatetime
    occurred_at: UtcDatetime
    activity: Activity
    project: CostOwner | None
    line: CostOwner | None
    job_id: str | None
    agent_id: str | None
    business_unit: str | None
    cost_centre: str | None
    source_kind: SourceKind
    source_id: str = Field(description="The job or request that this cost comes from.")
    item: str | None = Field(description="The model or the GPU.")
    path: str | None
    basis: Basis
    amount: Money | None = Field(description="Rounded. Empty while the price is unknown.")
    exact_amount: str | None = Field(description="All digits, for example `0.0000001 USD`.")
    price_id: str | None = Field(description="The price in the price book that was used.")
    input_tokens: BigInt | None
    output_tokens: BigInt | None
    cached_input_tokens: BigInt | None
    cache_write_tokens: BigInt | None
    requests: int | None
    gpu_count: int | None
    gpu_seconds: BigInt | None
    idle: bool | None = Field(
        description="True for GPU time in which a model server waited for requests."
    )
    notes: list[str]
    note: str
    corrects: Id | None


def money(amount: pricing.Money) -> Money:
    """Rounded, for showing it."""
    return Money(amount_micros=amount.rounded().micros, currency=amount.currency)


def entry_viewer() -> Callable[[LedgerEntry], CostEntryView]:
    project_name, line_name = (
        names(registry.get(Projects), BudgetScope.PROJECT),
        names(registry.get(Projects), BudgetScope.LINE),
    )

    def owner(key: str | None, name: Callable[[str | None], str]) -> CostOwner | None:
        return CostOwner(id=key, label=name(key)) if key else None

    def show(entry: LedgerEntry) -> CostEntryView:
        sent, scope = entry.entry, entry.entry.scope
        tokens = sent.usage if isinstance(sent.usage, TokenUsage) else None
        gpus = sent.usage if isinstance(sent.usage, GpuUsage) else None
        return CostEntryView(
            id=entry.id,
            recorded_at=entry.recorded_at,
            occurred_at=sent.occurred_at,
            activity=scope.activity,
            project=owner(scope.project_id, project_name),
            line=owner(scope.line_id, line_name),
            job_id=scope.job_id,
            agent_id=scope.agent_id,
            business_unit=scope.business_unit,
            cost_centre=scope.cost_centre,
            source_kind=sent.source.kind,
            source_id=sent.source.id,
            item=sent.item,
            path=sent.path,
            basis=entry.basis,
            amount=money(entry.amount) if entry.amount else None,
            exact_amount=str(entry.amount) if entry.amount else None,
            price_id=entry.price_id,
            input_tokens=tokens.input_tokens if tokens else None,
            output_tokens=tokens.output_tokens if tokens else None,
            cached_input_tokens=tokens.cached_input_tokens if tokens else None,
            cache_write_tokens=tokens.cache_write_tokens if tokens else None,
            requests=tokens.requests if tokens else None,
            gpu_count=gpus.gpu_count if gpus else None,
            gpu_seconds=gpus.gpu_seconds if gpus else None,
            idle=sent.idle,
            notes=list(entry.notes),
            note=sent.note,
            corrects=entry.corrects,
        )

    return show

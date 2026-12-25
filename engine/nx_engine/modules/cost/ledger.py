"""The ledger in the database: add entries, correct them and add them up."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, replace
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, case, exists, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from nx_engine.contracts.cost import (
    Activity,
    Basis,
    CostEntry,
    CostFilter,
    CostScope,
    CostSource,
    EntryPage,
    GroupBy,
    LedgerEntry,
    SourceKind,
    TotalRow,
    Totals,
)
from nx_engine.contracts.pricing import GpuUsage, Money, Pricing, TokenUsage
from nx_engine.contracts.projects import Projects, ProjectsError

from . import rules
from .models import EntryRow

BATCH = 500

_GROUP_COLUMNS: dict[GroupBy, InstrumentedAttribute[Any]] = {
    GroupBy.PROJECT: EntryRow.project_id,
    GroupBy.LINE: EntryRow.line_id,
    GroupBy.JOB: EntryRow.job_id,
    GroupBy.AGENT: EntryRow.agent_id,
    GroupBy.BUSINESS_UNIT: EntryRow.business_unit,
    GroupBy.COST_CENTRE: EntryRow.cost_centre,
    GroupBy.ACTIVITY: EntryRow.activity,
    GroupBy.MODEL: EntryRow.item,
}


def digest(entry: CostEntry) -> str:
    fields = asdict(entry)
    if entry.idle is None:  # as before this field was there, so that a repeat stays a repeat
        del fields["idle"]
    content = json.dumps(fields, sort_keys=True, default=str, ensure_ascii=True)
    kind = type(entry.usage).__name__
    return hashlib.sha256(f"{kind}:{content}".encode()).hexdigest()


def with_owner(scope: CostScope, projects: Projects) -> CostScope:
    """Fill in the project of the line, and the business unit and cost centre of the project."""
    try:
        if scope.project_id is None and scope.line_id is not None:
            scope = replace(scope, project_id=projects.get_line(scope.line_id).project_id)
        if scope.project_id is not None:
            project = projects.get(scope.project_id)
            scope = replace(
                scope,
                business_unit=scope.business_unit or project.business_unit or None,
                cost_centre=scope.cost_centre or project.cost_centre or None,
            )
    except ProjectsError:
        # a cost is real even when its project is gone: it stays, and shows as "not assigned"
        pass
    return scope


# --------------------------------------------------------------------------- rows


def write_row(
    entry: CostEntry,
    use: rules.PricedUse,
    *,
    entry_id: str,
    recorded_at: datetime,
    sent_digest: str,
    corrects: str | None = None,
) -> EntryRow:
    scope, usage = entry.scope, entry.usage
    tokens = usage if isinstance(usage, TokenUsage) else None
    gpus = usage if isinstance(usage, GpuUsage) else None
    return EntryRow(
        id=entry_id,
        key=entry.key,
        digest=sent_digest,
        recorded_at=recorded_at,
        occurred_at=entry.occurred_at,
        activity=scope.activity.value,
        project_id=scope.project_id,
        line_id=scope.line_id,
        job_id=scope.job_id,
        agent_id=scope.agent_id,
        business_unit=scope.business_unit,
        cost_centre=scope.cost_centre,
        source_kind=entry.source.kind.value,
        source_id=entry.source.id,
        item=entry.item,
        path=entry.path,
        input_tokens=tokens.input_tokens if tokens else None,
        output_tokens=tokens.output_tokens if tokens else None,
        cached_input_tokens=tokens.cached_input_tokens if tokens else None,
        cache_write_tokens=tokens.cache_write_tokens if tokens else None,
        requests=tokens.requests if tokens else None,
        gpu_count=gpus.gpu_count if gpus else None,
        gpu_time=gpus.seconds if gpus else None,
        idle=entry.idle,
        usage_estimated=entry.usage_estimated,
        measured=entry.measured_amount is not None,
        basis=use.basis.value,
        amount_micros=use.amount.micros if use.amount else None,
        amount_picos=use.amount.picos if use.amount else None,
        currency=use.amount.currency if use.amount else None,
        price_id=use.price_id,
        notes=list(use.notes),
        note=entry.note,
        corrects=corrects,
    )


def read_amount(row: EntryRow) -> Money | None:
    if row.amount_micros is None or row.amount_picos is None or row.currency is None:
        return None
    return Money(row.amount_micros, row.currency, row.amount_picos)


def read_entry(row: EntryRow) -> CostEntry:
    usage: TokenUsage | GpuUsage | None = None
    if row.input_tokens is not None and row.output_tokens is not None:
        usage = TokenUsage(
            row.input_tokens,
            row.output_tokens,
            row.cached_input_tokens,
            row.cache_write_tokens,
            row.requests or 1,
        )
    elif row.gpu_count is not None and row.gpu_time is not None:
        usage = GpuUsage(row.gpu_count, row.gpu_time)
    return CostEntry(
        key=row.key,
        occurred_at=row.occurred_at,
        scope=CostScope(
            activity=Activity(row.activity),
            project_id=row.project_id,
            line_id=row.line_id,
            job_id=row.job_id,
            agent_id=row.agent_id,
            business_unit=row.business_unit,
            cost_centre=row.cost_centre,
        ),
        source=CostSource(SourceKind(row.source_kind), row.source_id),
        item=row.item,
        path=row.path,
        usage=usage,
        usage_estimated=row.usage_estimated,
        measured_amount=read_amount(row) if row.measured and row.corrects is None else None,
        note=row.note,
        idle=row.idle,
    )


def read_row(row: EntryRow) -> LedgerEntry:
    return LedgerEntry(
        id=row.id,
        sequence=row.sequence,
        recorded_at=row.recorded_at,
        entry=read_entry(row),
        basis=Basis(row.basis),
        amount=read_amount(row),
        price_id=row.price_id,
        notes=tuple(row.notes),
        corrects=row.corrects,
    )


# --------------------------------------------------------------------------- questions


def conditions(chosen: CostFilter | None) -> list[ColumnElement[bool]]:
    if chosen is None:
        return []
    found: list[ColumnElement[bool]] = []
    if chosen.start is not None:
        found.append(EntryRow.occurred_at >= chosen.start)
    if chosen.end is not None:
        found.append(EntryRow.occurred_at < chosen.end)
    if chosen.known_at is not None:
        found.append(EntryRow.recorded_at <= chosen.known_at)
    if chosen.activity is not None:
        found.append(EntryRow.activity == chosen.activity.value)
    for column, wanted in (
        (EntryRow.project_id, chosen.project_id),
        (EntryRow.line_id, chosen.line_id),
        (EntryRow.job_id, chosen.job_id),
        (EntryRow.agent_id, chosen.agent_id),
        (EntryRow.business_unit, chosen.business_unit),
        (EntryRow.cost_centre, chosen.cost_centre),
    ):
        if wanted is not None:
            found.append(column == wanted if wanted else column.is_(None))
    if chosen.idle is not None:
        found.append(EntryRow.idle.is_(chosen.idle))
    if chosen.open_only:
        found += [EntryRow.corrects.is_(None), EntryRow.amount_micros.is_(None)]
        found.append(~_was_corrected(chosen))
    return found


def _was_corrected(chosen: CostFilter | None) -> ColumnElement[bool]:
    correction = aliased(EntryRow)
    found = exists().where(correction.corrects == EntryRow.id)
    if chosen is not None and chosen.known_at is not None:
        found = found.where(correction.recorded_at <= chosen.known_at)
    return found


def read_page(
    session: Session,
    chosen: CostFilter | None,
    cursor: str | None,
    limit: int,
    *,
    also: Sequence[ColumnElement[bool]] = (),
) -> EntryPage:
    after = rules.read_cursor(cursor, limit)
    query = (
        select(EntryRow)
        .where(EntryRow.sequence > after, *conditions(chosen), *also)
        .order_by(EntryRow.sequence)
        .limit(limit + 1)
    )
    rows = session.scalars(query).all()
    page = tuple(read_row(row) for row in rows[:limit])
    return EntryPage(page, str(page[-1].sequence) if len(rows) > limit else None)


def read_totals(session: Session, group_by: GroupBy, chosen: CostFilter | None) -> Totals:
    """Add up in the database, with whole numbers only."""
    column = _GROUP_COLUMNS.get(group_by)
    rows = _sums(session, column, chosen)
    total = _sums(session, None, chosen) if column is not None else rows
    keys = sorted(rows, key=lambda key: (key is None, key or ""))
    return Totals(
        group_by=group_by,
        rows=tuple(rows[key] for key in keys),
        total=total.get(None) or rules.add_up(None, []),
    )


def _sums(
    session: Session, column: InstrumentedAttribute[Any] | None, chosen: CostFilter | None
) -> dict[str | None, TotalRow]:
    where = conditions(chosen)
    key: list[Any] = [column] if column is not None else []

    def split(row: Sequence[Any]) -> tuple[str | None, Sequence[Any]]:
        return (row[0], row[1:]) if key else (None, row)

    money: dict[str | None, list[Money]] = {}
    amounts = (
        select(*key, EntryRow.currency, _sum(EntryRow.amount_micros), _sum(EntryRow.amount_picos))
        # a free entry has no real currency, so it does not open a column of its own
        .where(or_(EntryRow.amount_micros != 0, EntryRow.amount_picos != 0), *where)
        .group_by(*key, EntryRow.currency)
        .order_by(EntryRow.currency)
    )
    for found in session.execute(amounts):
        name, (currency, micros, picos) = split(found)
        picos_in_all = int(micros) * 1_000_000 + int(picos)
        money.setdefault(name, []).append(Money.from_picos(picos_in_all, currency))

    was_corrected = _was_corrected(chosen)
    still_open = and_(EntryRow.amount_micros.is_(None), ~was_corrected)
    estimated = and_(EntryRow.basis == Basis.ESTIMATED.value, ~was_corrected)
    counts: Select[Any] = select(
        *key,
        func.count(),
        _sum(case((still_open, 1), else_=0)),
        _sum(case((estimated, 1), else_=0)),
        _sum(EntryRow.input_tokens),
        _sum(EntryRow.output_tokens),
        _sum(EntryRow.gpu_count * EntryRow.gpu_time),
    ).where(EntryRow.corrects.is_(None), *where)
    if key:
        counts = counts.group_by(*key)

    result: dict[str | None, TotalRow] = {}
    for counted in session.execute(counts):
        name, (entries, open_entries, estimates, tokens_in, tokens_out, gpu) = split(counted)
        if not entries and name not in money:
            continue
        result[name] = TotalRow(
            key=name,
            amounts=tuple(money.get(name, ())),
            entries=int(entries),
            open_entries=int(open_entries),
            estimated_entries=int(estimates),
            input_tokens=int(tokens_in),
            output_tokens=int(tokens_out),
            gpu_seconds=int(gpu),
        )
    return result


def _sum(value: Any) -> ColumnElement[Any]:
    return func.coalesce(func.sum(value), 0)


# --------------------------------------------------------------------------- corrections


def corrections_of(session: Session, entry_id: str) -> Sequence[EntryRow]:
    return session.scalars(select(EntryRow).where(EntryRow.corrects == entry_id)).all()


def entries_at_a_price(session: Session, item: str, path: str) -> Iterator[Sequence[EntryRow]]:
    """The first entries for one item and one way of buying, in batches."""
    after = 0
    while True:
        rows = session.scalars(
            select(EntryRow)
            .where(
                EntryRow.sequence > after,
                EntryRow.item == item,
                EntryRow.path == path,
                EntryRow.corrects.is_(None),
                EntryRow.measured.is_(False),
            )
            .order_by(EntryRow.sequence)
            .limit(BATCH)
        ).all()
        if not rows:
            return
        after = rows[-1].sequence
        yield rows


def new_price(
    row: EntryRow, earlier: Iterable[EntryRow], pricing: Pricing
) -> tuple[rules.PricedUse, Money] | None:
    """What the price book says now, and the difference to what the ledger says.

    ``None`` when nothing changes: the price is still unknown, the amount is the same, or a person
    has set the amount.
    """
    corrections = list(earlier)
    if any(correction.basis == Basis.MEASURED.value for correction in corrections):
        return None
    use = rules.work_out_amount(read_entry(row), pricing)
    if use.amount is None:
        return None
    before = [read_amount(row), *(read_amount(correction) for correction in corrections)]
    known = [amount for amount in before if amount is not None and amount.total_picos != 0]
    if any(amount.currency != use.amount.currency for amount in known):
        return None
    difference = use.amount
    for amount in known:
        difference = difference - amount
    was_open = all(amount is None for amount in before)
    if difference.total_picos == 0 and not was_open:
        return None
    return use, difference

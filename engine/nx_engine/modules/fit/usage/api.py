"""Routes of the token use. The app adds `/api/v1/fit/usage` in front of each path."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Annotated, cast

import anyio.from_thread
import anyio.to_thread
from fastapi import APIRouter, Query, Request
from pydantic import Field, StringConstraints

from nx_engine.contracts import pricing
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.pricing import round_half_even
from nx_engine.core import db, registry
from nx_engine.core.types import BigInt, ContractModel, Id, Money, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from ..models import UsageImportRow, UsageRow
from ..service import FitService
from . import interpret, ranking
from .mapping import UsageMapping, UsageRole
from .prices import UsageSpendBasis, UsageSpendWhy
from .ranking import Ranked, UsageFilter, UsageGroup, UsageSort
from .service import Preview, UsageFile, UsageImportState, UsageService

router = APIRouter()

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]

WHY = {
    UsageSpendWhy.NONE: "",
    UsageSpendWhy.TODAYS_PRICE: "No price is known for these days, so the price of today is used.",
    UsageSpendWhy.ASSUMED_OUTPUT: "The output tokens are assumed.",
    UsageSpendWhy.NO_MODEL: "The file does not name the model.",
    UsageSpendWhy.NO_INPUT: "The file does not give the input tokens.",
    UsageSpendWhy.NO_OUTPUT: "The file does not give the output tokens.",
    UsageSpendWhy.NO_PRICE: "The price book has no price for this model name.",
    UsageSpendWhy.SEVERAL_PRICES: "The price book has several ways of buying this model.",
}


# --- What goes out ------------------------------------------------------------------------------------


class UsageColumn(ContractModel):
    name: str
    examples: list[str] = Field(description="Empty for a column with texts.")
    is_text: bool = Field(description="It holds prompts or other texts. The import never reads it.")


class UsageFileView(ContractModel):
    """A chosen file, and what its first lines show. Nothing is imported yet."""

    id: Id
    name: str
    size: BigInt
    columns: list[UsageColumn]
    mapping: UsageMapping = Field(description="A proposal. The user checks it.")
    mapping_name: str | None = Field(
        description="Set when a saved choice of columns fits this file."
    )


class UsageQuestion(ContractModel):
    code: str
    text: str
    needed: bool = Field(description="The import waits for this answer.")
    examples: list[str]


class UsageLineView(ContractModel):
    """One line of the file: what stands there, and what the app understood."""

    line: int
    cells: dict[UsageRole, str]
    problem: str | None = Field(description="Why the line does not count.")
    day: date | None
    time: UtcDatetime | None = Field(description="In UTC. Empty when the file gives a day only.")
    zone_assumed: bool = Field(
        description="The file gives no time zone, so the chosen one was used."
    )
    task: str | None
    agent: str | None
    model: str | None
    requests: BigInt | None
    input_tokens: BigInt | None
    output_tokens: BigInt | None
    output_assumed: bool
    spend: str | None = Field(description="With all digits, for example `0.0123 USD`.")


class UsageSkippedLines(ContractModel):
    code: str
    text: str
    count: int
    lines: list[int] = Field(description="The first ones, at most 5.")
    examples: list[str]


class UsagePreview(ContractModel):
    mapping: UsageMapping
    questions: list[UsageQuestion]
    lines: list[UsageLineView]
    sample_lines: int
    skipped: list[UsageSkippedLines]
    assumptions: list[str]
    already_imported: UsageImportView | None


class UsageSharedDays(ContractModel):
    file_name: str
    days: int


class UsageReport(ContractModel):
    """What was counted and what was left out. The totals are those of the file."""

    lines: int
    counted: int
    requests: BigInt
    input_tokens: BigInt
    output_tokens: BigInt
    assumed_output_tokens: BigInt
    spend: dict[str, str] = Field(description="The exact sum for each currency, from the file.")
    without: dict[str, int] = Field(
        description="Lines that do not say something, by what is missing."
    )
    skipped: list[UsageSkippedLines]
    assumptions: list[str]
    shared_days: list[UsageSharedDays] = Field(
        description="Other files with use of the same day, task, agent and model."
    )


class UsageImportView(ContractModel):
    id: Id
    project_id: str
    file_name: str
    size: BigInt
    state: UsageImportState
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    percent: float
    lines_read: int
    mapping: UsageMapping
    report: UsageReport | None
    problem: str | None
    next_step: str | None
    other_import: str | None


class UsageMappingView(ContractModel):
    id: Id
    name: str
    mapping: UsageMapping
    used_at: UtcDatetime


class UsageSpend(ContractModel):
    """The spend in one currency, by where it comes from."""

    amount: Money
    from_file: Money
    calculated: Money = Field(description="Tokens × the list price of the day.")
    estimated: Money = Field(description="The same, with something assumed.")


class UsageItem(ContractModel):
    """The use of one task, agent or model."""

    name: str | None = Field(description="Empty when the files do not name it.")
    lines: int
    requests: BigInt
    lines_without_requests: int
    input_tokens: BigInt
    output_tokens: BigInt
    assumed_output_tokens: BigInt
    lines_without_input: int
    lines_without_output: int
    ratio: str | None = Field(description="Input tokens for each output token, such as `4.0`.")
    spend: list[UsageSpend]
    lines_without_spend: int
    share_percent: float | None = Field(description="Of the known spend in the ranking currency.")
    first_day: date | None
    last_day: date | None


class UsageGap(ContractModel):
    """Lines whose spend is unknown or estimated."""

    model: str | None
    basis: UsageSpendBasis
    why: UsageSpendWhy
    text: str
    lines: int
    requests: BigInt


class UsageRanking(ContractModel):
    group_by: UsageGroup
    sort: UsageSort
    currency: str | None = Field(description="The currency of the ranking. Nothing is converted.")
    currencies: list[str]
    items: list[UsageItem]
    total: UsageItem
    gaps: list[UsageGap]


class UsageRowView(ContractModel):
    """The use of one day, task, agent and model from one file."""

    id: str
    import_id: Id
    file_name: str
    first_line: int
    last_line: int
    lines: int
    day: date
    task: str | None
    agent: str | None
    model: str | None
    requests: BigInt
    input_tokens: BigInt | None
    output_tokens: BigInt | None
    output_assumed: bool
    cached_tokens: BigInt
    spend: Money | None
    spend_basis: UsageSpendBasis
    spend_note: str
    price_id: str | None


# --- What comes in ------------------------------------------------------------------------------------


class UsageFileChoice(ContractModel):
    path: Annotated[str, StringConstraints(min_length=1, max_length=4_096)] = Field(
        description="A file on the computer that runs the engine."
    )


class UsagePreviewRequest(ContractModel):
    project_id: Id
    mapping: UsageMapping


class UsageImportRequest(ContractModel):
    file_id: Id
    project_id: Id
    mapping: UsageMapping
    replace: bool = Field(False, description="Take the place of an earlier import of this file.")
    save_as: Text | None = Field(None, description="Keep these answers for the next file.")


class UsageRemoval(ContractModel):
    reason: Text


class UsagePriceChoice(ContractModel):
    """Which price belongs to a model name in the files."""

    project_id: Id
    model: Text
    item: Text
    path: Text


class UsageChanged(ContractModel):
    changed: int


# --- Files --------------------------------------------------------------------------------------------


def _service() -> UsageService:
    return cast(FitService, registry.get(Fit)).usage


@router.post(
    "/files",
    status_code=201,
    openapi_extra={"x-audit": "Changes nothing: it looks at a file."},
)
def open_usage_file(body: UsageFileChoice) -> UsageFileView:
    """Look at a file on this computer. It is read from its place, whatever its size."""
    service = _service()
    return _file(service, service.open_path(Path(body.path)))


@router.put(
    "/files/content",
    status_code=201,
    openapi_extra={
        "x-audit": "Changes no data: the file is only looked at until its import starts.",
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        },
    },
)
async def send_usage_file(
    request: Request, name: Annotated[str, Query(min_length=1, max_length=300)]
) -> UsageFileView:
    """Send a file as the body of the request. A browser does this, because it knows no paths. The
    copy is deleted after the import."""
    body = _Body(request.stream())

    def store() -> UsageFileView:
        service = _service()
        return _file(service, service.open_stream(body, name))

    return await anyio.to_thread.run_sync(store)


@router.delete(
    "/files/{file_id}",
    status_code=204,
    openapi_extra={"x-audit": "Changes no data: it forgets a file that was not imported."},
)
def close_usage_file(file_id: Id) -> None:
    """Forget a file that is not imported."""
    _service().close_file(file_id)


@router.post(
    "/files/{file_id}/preview",
    openapi_extra={"x-audit": "Changes nothing: it shows what an import would do."},
)
def preview_usage(file_id: Id, body: UsagePreviewRequest) -> UsagePreview:
    """Show what the app understands with these answers. Nothing is saved."""
    service = _service()
    return _preview(service.preview(service.file(file_id), body.mapping, body.project_id))


# --- Imports ------------------------------------------------------------------------------------------


@router.post(
    "/imports",
    status_code=202,
    openapi_extra={"x-audit": ["fit.usage_import_started", "fit.usage_imported"]},
)
def import_usage(body: UsageImportRequest) -> UsageImportView:
    """Read the whole file in the background. The same file counts only once in a project."""
    row = _service().start_import(
        body.file_id, body.project_id, body.mapping, replace=body.replace, save_as=body.save_as
    )
    return _import(row)


@router.get("/imports")
def list_usage_imports(project_id: Id) -> list[UsageImportView]:
    """All imports of a project, the newest first."""
    return [_import(row) for row in _service().imports(project_id)]


@router.get("/imports/{import_id}")
def get_usage_import(import_id: Id) -> UsageImportView:
    """One import with its progress or its report."""
    return _import(_service().get_import(import_id))


@router.post(
    "/imports/{import_id}/cancel",
    openapi_extra={"x-audit": ["fit.usage_import_stopped"]},
)
def cancel_usage_import(import_id: Id) -> UsageImportView:
    """Stop an import that is running. Nothing of it stays."""
    return _import(_service().cancel(import_id))


@router.post("/imports/{import_id}/remove", openapi_extra={"x-audit": ["fit.usage_removed"]})
def remove_usage_import(import_id: Id, body: UsageRemoval) -> UsageImportView:
    """Take the numbers of an import out of the ranking. The import stays on the record."""
    return _import(_service().remove(import_id, body.reason))


@router.get("/mappings", openapi_extra={"x-right": "build"})
def list_usage_mappings() -> list[UsageMappingView]:
    """Saved choices of columns, the one used last first."""
    return [
        UsageMappingView(
            id=row.id,
            name=row.name,
            mapping=UsageMapping.model_validate(row.mapping),
            used_at=row.used_at,
        )
        for row in _service().mappings()
    ]


@router.delete(
    "/mappings/{mapping_id}",
    status_code=204,
    openapi_extra={"x-right": "build", "x-audit": ["fit.usage_mapping_deleted"]},
)
def delete_usage_mapping(mapping_id: Id) -> None:
    """Delete a saved choice of columns. Earlier imports stay as they are."""
    _service().delete_mapping(mapping_id)


# --- Ranking ------------------------------------------------------------------------------------------


@router.get("/ranking")
def rank_usage(
    project_id: Id,
    group_by: UsageGroup = UsageGroup.TASK,
    sort: UsageSort = UsageSort.SPEND,
    ascending: bool = False,
    currency: Annotated[str | None, Query(pattern=r"^[A-Z]{3}$")] = None,
    first_day: date | None = None,
    last_day: date | None = None,
    import_id: Id | None = None,
) -> UsageRanking:
    """Rank tasks, agents or models. Unknown values come last, and never count as zero."""
    _service()
    chosen = UsageFilter(
        project_id=project_id, first_day=first_day, last_day=last_day, import_id=import_id
    )
    with db.read_session() as session:
        found = ranking.rank(
            session, chosen, group_by, sort, ascending=ascending, currency=currency
        )
        missing = ranking.gaps(session, chosen)
    whole = found.total.spent(found.currency)
    return UsageRanking(
        group_by=group_by,
        sort=sort,
        currency=found.currency,
        currencies=list(found.currencies),
        items=[_item(item, found.currency, whole) for item in found.items],
        total=_item(found.total, found.currency, whole),
        gaps=[
            UsageGap(
                model=gap.model or None,
                basis=gap.basis,
                why=UsageSpendWhy(gap.why),
                text=WHY[UsageSpendWhy(gap.why)],
                lines=gap.lines,
                requests=gap.requests,
            )
            for gap in missing
        ],
    )


@router.get("/rows")
def list_usage_rows(
    project_id: Id,
    page: PageQuery,
    task: Annotated[str | None, Query(description="Empty text: the file names no task.")] = None,
    agent: str | None = None,
    model: str | None = None,
    import_id: Id | None = None,
    first_day: date | None = None,
    last_day: date | None = None,
) -> Page[UsageRowView]:
    """The use behind a number: one row for each day, task, agent and model of a file."""
    chosen = UsageFilter(
        project_id=project_id,
        task=task,
        agent=agent,
        model=model,
        import_id=import_id,
        first_day=first_day,
        last_day=last_day,
    )
    with db.read_session() as session:
        found, cursor = ranking.rows(session, chosen, page.cursor, page.limit)
    return Page(items=[_row(row, name) for row, name in found], next_cursor=cursor)


@router.put("/prices", openapi_extra={"x-audit": ["fit.usage_price_chosen"]})
def choose_usage_price(body: UsagePriceChoice) -> UsageChanged:
    """Say which price in the price book belongs to a model name, and calculate again."""
    changed = _service().choose_price(body.project_id, body.model, body.item, body.path)
    return UsageChanged(changed=changed)


@router.post("/calculate-again", openapi_extra={"x-audit": ["fit.usage_calculated_again"]})
def calculate_usage_again(project_id: Id) -> UsageChanged:
    """Use the prices of now wherever a file does not give the spend."""
    return UsageChanged(changed=_service().calculate_again(project_id))


# --- Helpers ------------------------------------------------------------------------------------------


class _Body:
    """Lets a worker thread read the body of a request, block by block."""

    def __init__(self, chunks: AsyncIterator[bytes]) -> None:
        self._chunks = chunks

    def read(self, size: int = -1, /) -> bytes:
        """The next block as it arrives, whatever its size. Empty at the end."""
        while (block := anyio.from_thread.run(self._next)) is not None:
            if block:
                return block
        return b""

    async def _next(self) -> bytes | None:
        return await anext(self._chunks, None)


def _file(service: UsageService, file: UsageFile) -> UsageFileView:
    proposed, name = service.propose(file)
    return UsageFileView(
        id=file.id,
        name=file.name,
        size=file.size,
        columns=[
            UsageColumn(name=c.name, examples=list(c.examples), is_text=c.is_text)
            for c in service.columns(file)
        ],
        mapping=proposed,
        mapping_name=name,
    )


def _preview(found: Preview) -> UsagePreview:
    lines = []
    for line in found.lines:
        use, moment = line.use, line.moment
        lines.append(
            UsageLineView(
                line=line.number,
                cells=line.cells,
                problem=interpret.REASONS[line.problem] if line.problem else None,
                day=moment.day if moment else None,
                time=moment.at if moment else None,
                zone_assumed=moment.zone_assumed if moment else False,
                task=use.task or None if use else None,
                agent=use.agent or None if use else None,
                model=use.model or None if use else None,
                requests=use.requests if use else None,
                input_tokens=use.input_tokens if use else None,
                output_tokens=use.output_tokens if use else None,
                output_assumed=use.output_assumed if use else False,
                spend=(
                    str(pricing.Money.from_picos(use.spend_picos, use.currency))
                    if use and use.spend_picos is not None and use.currency
                    else None
                ),
            )
        )
    return UsagePreview(
        mapping=found.mapping,
        questions=[
            UsageQuestion(code=q.code, text=q.text, needed=q.needed, examples=list(q.examples))
            for q in found.questions
        ],
        lines=lines,
        sample_lines=found.sample_lines,
        skipped=[
            UsageSkippedLines(
                code=code, text=interpret.REASONS[code], count=count, lines=[], examples=[]
            )
            for code, count in found.skipped.items()
        ],
        assumptions=list(found.assumptions),
        already_imported=_import(found.already_imported) if found.already_imported else None,
    )


def _import(row: UsageImportRow) -> UsageImportView:
    report = row.report
    if report is not None:
        skipped = [{**each, "text": interpret.REASONS[each["code"]]} for each in report["skipped"]]
        report = {**report, "skipped": skipped}
    ended = row.state != UsageImportState.RUNNING
    return UsageImportView(
        id=row.id,
        project_id=row.project_id,
        file_name=row.file_name,
        size=row.size,
        state=UsageImportState(row.state),
        started_at=row.created_at,
        finished_at=row.finished_at,
        percent=100.0 if ended else round(100 * row.bytes_read / max(row.size, 1), 1),
        lines_read=row.lines_read,
        mapping=UsageMapping.model_validate(row.mapping),
        report=UsageReport.model_validate(report) if report is not None else None,
        problem=row.problem,
        next_step=row.next_step,
        other_import=row.other_import,
    )


def _money(picos: int, currency: str) -> Money:
    return Money(
        amount_micros=pricing.Money.from_picos(picos, currency).rounded().micros, currency=currency
    )


def _item(item: Ranked, currency: str | None, whole: int | None) -> UsageItem:
    spent = item.spent(currency)
    return UsageItem(
        name=item.name or None,
        lines=item.lines,
        requests=item.requests,
        lines_without_requests=item.lines_without_requests,
        input_tokens=item.input_tokens,
        output_tokens=item.output_tokens,
        assumed_output_tokens=item.assumed_output_tokens,
        lines_without_input=item.lines_without_input,
        lines_without_output=item.lines_without_output,
        ratio=_one_place(item.ratio) if item.ratio is not None else None,
        spend=[
            UsageSpend(
                amount=_money(sum(parts.values()), code),
                from_file=_money(parts.get(UsageSpendBasis.FILE, 0), code),
                calculated=_money(parts.get(UsageSpendBasis.CALCULATED, 0), code),
                estimated=_money(parts.get(UsageSpendBasis.ESTIMATED, 0), code),
            )
            for code, parts in sorted(item.spend.items(), key=lambda p: (p[0] != currency, p[0]))
        ],
        lines_without_spend=item.lines_without_spend,
        share_percent=(
            round_half_even(Fraction(1000 * spent, whole)) / 10
            if spent is not None and whole is not None and whole > 0
            else None
        ),
        first_day=item.first_day,
        last_day=item.last_day,
    )


def _one_place(value: Fraction) -> str:
    return str(Decimal(round_half_even(value * 10)).scaleb(-1))


def _row(row: UsageRow, file_name: str) -> UsageRowView:
    spend = None
    if row.spend_micros is not None and row.currency:
        amount = pricing.Money(row.spend_micros, row.currency, row.spend_picos or 0).rounded()
        spend = Money(amount_micros=amount.micros, currency=amount.currency)
    return UsageRowView(
        id=str(row.id),
        import_id=row.import_id,
        file_name=file_name,
        first_line=row.first_line,
        last_line=row.last_line,
        lines=row.lines,
        day=row.day,
        task=row.task or None,
        agent=row.agent or None,
        model=row.model or None,
        requests=row.requests,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        output_assumed=row.output_assumed,
        cached_tokens=row.cached_tokens,
        spend=spend,
        spend_basis=UsageSpendBasis(row.spend_basis),
        spend_note=WHY[UsageSpendWhy(row.spend_why)],
        price_id=row.price_id,
    )


UsagePreview.model_rebuild()

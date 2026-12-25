"""Which column means what, and the rules for what a file does not say."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from nx_engine.core.types import ContractModel

from .values import DateOrder, DecimalMark


class UsageRole(StrEnum):
    """What a column can mean."""

    DAY = "day"
    TASK = "task"
    AGENT = "agent"
    MODEL = "model"
    REQUESTS = "requests"
    INPUT = "input_tokens"
    OUTPUT = "output_tokens"
    CACHED = "cached_input_tokens"
    CACHE_WRITE = "cache_write_tokens"
    SPEND = "spend"
    CURRENCY = "currency"


COUNTS = (
    UsageRole.REQUESTS,
    UsageRole.INPUT,
    UsageRole.OUTPUT,
    UsageRole.CACHED,
    UsageRole.CACHE_WRITE,
)
NAMES = (UsageRole.TASK, UsageRole.AGENT, UsageRole.MODEL)

Column = Annotated[str, StringConstraints(min_length=1, max_length=500)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class UsageMapping(ContractModel):
    """The user's answers for one file. It can be saved and used for the next file."""

    columns: dict[UsageRole, Column] = Field(default_factory=dict)

    task_for_all: Name | None = Field(None, description="When no column names the task.")
    model_for_all: Name | None = Field(None, description="When no column names the model.")
    day_for_all: date | None = Field(None, description="When the file has no dates.")
    currency: Currency | None = Field(None, description="When no column names the currency.")
    output_percent: Annotated[Decimal, Field(ge=0, le=10_000)] | None = Field(
        None,
        description="When the file has no output tokens: assume this share of the input tokens. "
        "Left out, the output stays unknown.",
    )
    cached_is_extra: bool = Field(
        False, description="Cached tokens are not part of the input tokens, so they are added."
    )
    decimal_mark: DecimalMark | None = None
    date_order: DateOrder | None = None
    time_zone: Annotated[str, StringConstraints(max_length=64)] = Field(
        "UTC", description="For times without a zone, such as `Asia/Kolkata`."
    )

    def column(self, role: UsageRole) -> str | None:
        return self.columns.get(role)


_KNOWN: dict[UsageRole, tuple[str, ...]] = {
    UsageRole.DAY: ("date", "day", "timestamp", "usagedate", "createdat", "starttime", "time", "datetime",
               "created", "period", "month", "dateutc", "usagedateutc"),
    UsageRole.TASK: ("task", "taskname", "workload", "usecase", "feature", "operation", "workflow",
                "tasktype", "taskid"),
    UsageRole.AGENT: ("agent", "agentname", "agentid", "application", "app", "service", "apikeyname",
                 "client"),
    UsageRole.MODEL: ("model", "modelname", "modelid", "modelversion"),
    UsageRole.REQUESTS: ("requests", "requestcount", "numrequests", "nrequests", "calls", "callcount",
                    "nummodelrequests"),
    UsageRole.INPUT: ("inputtokens", "prompttokens", "tokensin", "tokensinput", "input", "totalinputtokens",
                 "tokensprompt"),
    UsageRole.OUTPUT: ("outputtokens", "completiontokens", "tokensout", "tokensoutput", "output",
                  "generatedtokens", "totaloutputtokens", "tokenscompletion"),
    UsageRole.CACHED: ("cachedinputtokens", "cachedtokens", "inputcachedtokens", "cachereadinputtokens",
                  "cachereadtokens"),
    UsageRole.CACHE_WRITE: ("cachewritetokens", "cachecreationinputtokens", "cachecreationtokens"),
    UsageRole.SPEND: ("spend", "cost", "totalcost", "amount", "costusd", "spendusd", "costeur", "price",
                 "totalspend", "costinr"),
    UsageRole.CURRENCY: ("currency", "currencycode"),
}  # fmt: skip
_TEXTS = re.compile(
    r"prompt|message|completion|response|content|text|answer|question|instruction|^input$|^output$",
    re.IGNORECASE,
)


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def guess_columns(columns: Iterable[str], texts: Collection[str]) -> dict[UsageRole, Column]:
    """The first proposal. The user sees it before anything is imported."""
    open_columns = [name for name in columns if name not in texts]
    found: dict[UsageRole, Column] = {}
    for role, known in _KNOWN.items():
        for wanted in known:
            for name in open_columns:
                last = _plain(name.rsplit(".", 1)[-1])
                if name not in found.values() and wanted in (_plain(name), last):
                    found[role] = name
                    break
            if role in found:
                break
    return found


def guess_currency(columns: dict[UsageRole, Column]) -> str | None:
    """``cost_usd`` names its currency."""
    match = re.search(r"(?:^|[^a-z])(usd|eur|gbp|inr)$", columns.get(UsageRole.SPEND, "").lower())
    return match[1].upper() if match else None


def looks_like_text(name: str, examples: Iterable[object]) -> bool:
    """True for a column that holds prompts, answers or other long text (never read by default)."""
    texts = [value for value in examples if isinstance(value, str) and value.strip()]
    if any(len(value) > 200 for value in texts):
        return True
    last = name.rsplit(".", 1)[-1]
    if _TEXTS.search(last) is None or "token" in last.lower():
        return False
    return any(re.search(r"[A-Za-z]{2,}.*\s", value) for value in texts)

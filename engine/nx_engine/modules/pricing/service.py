"""The price book. It follows ``nx_engine.contracts.pricing.Pricing``."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, fields, replace
from datetime import date, datetime
from importlib import resources
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import (
    PRICES_CHANGED,
    Blended,
    GpuPrice,
    Money,
    PriceAnswer,
    PricingError,
    PurchasePath,
    TokenMix,
    TokenPrice,
    TokenRates,
    blend,
    day_of,
    decimal_to_micros,
    pick_price,
    price_needs_check,
)
from nx_engine.contracts.security import Audit
from nx_engine.modules.pricing.models import PriceRow

type AnyPrice = TokenPrice | GpuPrice
type Sessions = Callable[[], AbstractContextManager[Session]]
type Publish = Callable[[str, dict[str, Any]], None]

MAX_PAGE = 200
_LINK = re.compile(r"https?://[^\s/]+\S*")


@dataclass(frozen=True, slots=True, kw_only=True)
class NewPrice:
    """A price as a person or a file gives it. Either ``rates`` or ``hourly_micros`` is filled."""

    item: str
    path: str
    currency: str
    starts_on: date
    read_on: date
    source_url: str | None = None
    source_note: str = ""
    rates: tuple[TokenRates, ...] = ()
    hourly_micros: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BookEntry:
    """A price with its place in the book, for the screen."""

    price: AnyPrice
    created_at: datetime
    withdrawn_at: datetime | None
    withdrawn_because: str | None
    needs_check: bool


class SameDayError(PricingError):
    """Two prices would start on the same day, so the user has to choose."""

    def __init__(self, existing: AnyPrice, item: str) -> None:
        super().__init__(
            "price_same_day",
            f"There is already a price for {item} by {existing.path} that starts on "
            f"{existing.starts_on.isoformat()}: {describe(existing)}.",
            "Choose which one counts: keep the old price, or replace it and write down why.",
        )
        self.existing = existing


class PriceBook:
    """Every change is one database transaction with its entry in the activity log."""

    is_sample_data = False

    def __init__(
        self,
        sessions: Sessions,
        audit: Audit,
        now: Callable[[], datetime],
        new_id: Callable[[], str],
        publish: Publish = lambda topic, data: None,
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._now = now
        self._new_id = new_id
        self._publish = publish

    # the contract

    def price(
        self, model: str, path: str | PurchasePath, at: datetime, currency: str | None = None
    ) -> PriceAnswer[TokenPrice]:
        way = PurchasePath.parse(path)
        found = [p for p in self._counting("token", model, way) if isinstance(p, TokenPrice)]
        return pick_price(found, f"{model} by {way}", at, self._today(), currency)

    def gpu_price(
        self, gpu: str, path: str | PurchasePath, at: datetime, currency: str | None = None
    ) -> PriceAnswer[GpuPrice]:
        way = PurchasePath.parse(path)
        found = [p for p in self._counting("gpu", gpu, way) if isinstance(p, GpuPrice)]
        return pick_price(found, f"{gpu} by {way}", at, self._today(), currency)

    def blended(
        self,
        model: str,
        path: str | PurchasePath,
        at: datetime,
        mix: TokenMix,
        currency: str | None = None,
    ) -> tuple[PriceAnswer[TokenPrice], Blended | None]:
        answer = self.price(model, path, at, currency)
        return answer, blend(answer.price, mix) if answer.price else None

    def paths(self, model: str, at: datetime) -> tuple[TokenPrice, ...]:
        prices = [p for p in self._counting("token", model) if isinstance(p, TokenPrice)]
        ways = sorted({str(price.path) for price in prices})
        answers = (
            pick_price([p for p in prices if str(p.path) == way], model, at, self._today())
            for way in ways
        )
        return tuple(answer.price for answer in answers if answer.price)

    def get(self, price_id: str) -> AnyPrice | None:
        with self._sessions() as session:
            row = session.get(PriceRow, price_id)
            return read_row(row) if row else None

    # the screen

    def entries(
        self,
        *,
        text: str = "",
        withdrawn: bool = False,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[tuple[BookEntry, ...], str | None]:
        """All prices by item, way of buying and start date. Withdrawn ones only on request."""
        if not 1 <= limit <= MAX_PAGE:
            raise PricingError(
                "limit_invalid",
                f"A page can hold 1 to {MAX_PAGE} prices, not {limit}.",
                f"Ask for {MAX_PAGE} at most, and use the cursor for the rest.",
            )
        query = select(PriceRow).order_by(
            PriceRow.item, PriceRow.path, PriceRow.starts_on.desc(), PriceRow.id
        )
        if not withdrawn:
            query = query.where(PriceRow.withdrawn_at.is_(None))
        if text.strip():
            wanted = text.strip()
            query = query.where(
                PriceRow.item.icontains(wanted, autoescape=True)
                | PriceRow.path.icontains(wanted, autoescape=True)
            )
        with self._sessions() as session:
            rows = session.scalars(query).all()
            start = 0
            if cursor is not None:
                place = next((n for n, row in enumerate(rows) if row.id == cursor), None)
                if place is None:
                    raise PricingError(
                        "cursor_invalid",
                        "This is not a cursor from an earlier page.",
                        "Start at page one.",
                    )
                start = place + 1
            page = rows[start : start + limit]
            more = page[-1].id if start + limit < len(rows) else None
            return tuple(self._entry(row) for row in page), more

    def add(self, new: NewPrice, *, replace_id: str | None = None, reason: str = "") -> AnyPrice:
        """Save a price.

        When another price starts on the same day, this raises ``SameDayError``. To replace that
        price, send its ID as ``replace_id`` with a reason. The old one stays in the book, marked
        as withdrawn.
        """
        try:
            with self._sessions() as session:
                price = self._add(session, new, replace_id, reason)
                session.commit()
        except IntegrityError as error:
            # somebody saved a price for the same day between our look and our insert
            existing = self.same_day(new)
            if existing is None:
                raise
            raise SameDayError(existing, new.item) from error
        self._changed(price.id, replace_id)
        return price

    def add_all(self, prices: Sequence[tuple[NewPrice, str | None]], reason: str) -> list[AnyPrice]:
        """Save the prices of an import together, or none of them."""
        with self._sessions() as session:
            saved = [self._add(session, new, replace_id, reason) for new, replace_id in prices]
            session.commit()
        for price, (_, replace_id) in zip(saved, prices, strict=True):
            self._changed(price.id, replace_id)
        return saved

    def confirm(self, price_id: str, read_on: date) -> AnyPrice:
        """Somebody compared the price with its source on this day, and it is still right."""
        with self._sessions() as session:
            row = self._row(session, price_id)
            if read_on > self._today():
                raise PricingError(
                    "date_in_future",
                    f"{read_on.isoformat()} is in the future, so nobody has read the price then.",
                    "Enter today or an earlier day.",
                )
            if read_on > row.read_on:
                self._log(session, "pricing.price_confirmed", row, {"read_on": read_on.isoformat()})
                row.read_on = read_on
                session.commit()
            return read_row(row)

    def withdraw(self, price_id: str, reason: str) -> AnyPrice:
        """Take a wrong price out of use. It stays in the book with the reason."""
        with self._sessions() as session:
            row = self._row(session, price_id)
            self._withdraw(session, row, reason)
            session.commit()
            price = read_row(row)
        self._changed(price_id, None)
        return price

    def same_day(self, new: NewPrice) -> AnyPrice | None:
        """The price that starts on the same day, if there is one."""
        with self._sessions() as session:
            row = self._same_day_row(session, new)
            return read_row(row) if row else None

    def add_built_in(self) -> int:
        """Add the prices that come with the app and are not in the book yet.

        A price that the user entered for the same day wins, and the user is not asked at start.
        """
        added = 0
        with self._sessions() as session:
            known = set(session.scalars(select(PriceRow.id).where(PriceRow.built_in)))
            for price_id, new in built_in_prices():
                if price_id in known:
                    continue
                check_new(new, self._today())
                row = write_row(new, price_id, self._now(), built_in=True)
                if self._same_day_row(session, new) is not None:
                    row.withdrawn_at = self._now()
                    row.withdrawn_because = "Your own price for this day counts."
                session.add(row)
                session.flush()
                self._log(session, "pricing.built_in_price_added", row, {})
                added += 1
            session.commit()
        return added

    # inside

    def _today(self) -> date:
        return day_of(self._now())

    def _counting(self, kind: str, item: str, path: PurchasePath | None = None) -> list[AnyPrice]:
        query = select(PriceRow).where(
            PriceRow.kind == kind, PriceRow.item == item, PriceRow.withdrawn_at.is_(None)
        )
        if path is not None:
            query = query.where(PriceRow.path == str(path))
        with self._sessions() as session:
            return [read_row(row) for row in session.scalars(query)]

    def _entry(self, row: PriceRow) -> BookEntry:
        price = read_row(row)
        return BookEntry(
            price=price,
            created_at=row.created_at,
            withdrawn_at=row.withdrawn_at,
            withdrawn_because=row.withdrawn_because,
            needs_check=row.withdrawn_at is None and price_needs_check(price, self._today()),
        )

    def _row(self, session: Session, price_id: str) -> PriceRow:
        row = session.get(PriceRow, price_id)
        if row is None:
            raise PricingError(
                "price_not_found",
                f"There is no price with the ID “{price_id}”.",
                "Open the price book and choose a price from the list.",
            )
        return row

    def _same_day_row(self, session: Session, new: NewPrice) -> PriceRow | None:
        return session.scalar(
            select(PriceRow).where(
                PriceRow.kind == _kind(new),
                PriceRow.item == new.item,
                PriceRow.path == str(PurchasePath.parse(new.path)),
                PriceRow.starts_on == new.starts_on,
                PriceRow.withdrawn_at.is_(None),
            )
        )

    def _add(
        self, session: Session, new: NewPrice, replace_id: str | None, reason: str
    ) -> AnyPrice:
        new = replace(new, item=new.item.strip(), source_note=new.source_note.strip())
        check_new(new, self._today())
        old = self._row(session, replace_id) if replace_id else None
        if old is not None:
            if (old.kind, old.item, old.path) != (
                _kind(new),
                new.item,
                str(PurchasePath.parse(new.path)),
            ):
                raise PricingError(
                    "price_other_item",
                    "The price to replace belongs to another model, GPU or way of buying.",
                    "Choose the price of the same item, or save this one as a new price.",
                )
            self._withdraw(session, old, reason)
            session.flush()
        existing = self._same_day_row(session, new)
        if existing is not None:
            raise SameDayError(read_row(existing), new.item)
        row = write_row(new, self._new_id(), self._now(), replaces=replace_id)
        session.add(row)
        session.flush()
        self._log(session, "pricing.price_added", row, {"replaces": replace_id})
        return read_row(row)

    def _withdraw(self, session: Session, row: PriceRow, reason: str) -> None:
        if not reason.strip():
            raise PricingError(
                "reason_missing",
                "A price that was in use needs a reason to be replaced or withdrawn.",
                "Write down why, for example “typing mistake” or “new contract”.",
            )
        if row.withdrawn_at is not None:
            raise PricingError(
                "price_withdrawn",
                "This price has already been replaced or withdrawn.",
                "Reload the price book and choose a price that counts.",
            )
        row.withdrawn_at = self._now()
        row.withdrawn_because = reason.strip()
        self._log(session, "pricing.price_withdrawn", row, {"reason": reason.strip()[:300]})

    def _log(
        self, session: Session, action: str, row: PriceRow, details: dict[str, str | None]
    ) -> None:
        facts = {"item": row.item, "path": row.path, "starts_on": row.starts_on.isoformat()}
        self._audit.record(action, "price", row.id, {**facts, **details}, session=session)

    def _changed(self, price_id: str, replaced: str | None) -> None:
        self._publish(PRICES_CHANGED, {"price_id": price_id, "replaces": replaced})


# --------------------------------------------------------------------------- rows and files


def _kind(new: NewPrice) -> str:
    return "gpu" if new.hourly_micros is not None else "token"


def check_new(new: NewPrice, today: date) -> None:
    """Refuse a price that nobody could check later."""
    if not new.item:
        raise PricingError(
            "item_missing", "This price does not say what it is for.", "Enter the model or the GPU."
        )
    if bool(new.rates) == (new.hourly_micros is not None):
        raise PricingError(
            "price_kind_unclear",
            "A price is either for tokens or for a GPU hour.",
            "Fill in the token rates, or the hourly price, but not both.",
        )
    if new.source_url is None and not new.source_note:
        raise PricingError(
            "source_missing",
            "This price has no source, so nobody could check it later.",
            "Add the link to the price page, or name the contract it comes from.",
        )
    if new.source_url is not None and not _LINK.fullmatch(new.source_url):
        raise PricingError(
            "source_not_a_link",
            f"“{new.source_url[:100]}” is not a web link.",
            "Copy the address of the price page, starting with https://.",
        )
    if new.read_on > today:
        raise PricingError(
            "date_in_future",
            f"{new.read_on.isoformat()} is in the future, so nobody has read the price then.",
            "Enter the day on which you read the price at its source.",
        )


def write_row(
    new: NewPrice,
    price_id: str,
    now: datetime,
    *,
    built_in: bool = False,
    replaces: str | None = None,
) -> PriceRow:
    row = PriceRow(
        id=price_id,
        kind=_kind(new),
        item=new.item,
        path=str(PurchasePath.parse(new.path)),
        currency=Money.zero(new.currency).currency,
        starts_on=new.starts_on,
        read_on=new.read_on,
        source_url=new.source_url,
        source_note=new.source_note,
        built_in=built_in,
        replaces=replaces,
        rates=[{f.name: getattr(rate, f.name) for f in fields(TokenRates)} for rate in new.rates]
        or None,
        hourly_micros=new.hourly_micros,
        created_at=now,
    )
    read_row(row)  # the contract's own checks
    return row


def read_row(row: PriceRow) -> AnyPrice:
    path = PurchasePath.parse(row.path)
    if row.kind == "gpu":
        assert row.hourly_micros is not None
        return GpuPrice(
            id=row.id,
            path=path,
            currency=row.currency,
            starts_on=row.starts_on,
            read_on=row.read_on,
            source_url=row.source_url,
            source_note=row.source_note,
            built_in=bool(row.built_in),
            replaces=row.replaces,
            gpu=row.item,
            hourly_micros=row.hourly_micros,
        )
    return TokenPrice(
        id=row.id,
        path=path,
        currency=row.currency,
        starts_on=row.starts_on,
        read_on=row.read_on,
        source_url=row.source_url,
        source_note=row.source_note,
        built_in=bool(row.built_in),
        replaces=row.replaces,
        model=row.item,
        rates=tuple(TokenRates(**rate) for rate in row.rates or ()),
    )


def describe(price: AnyPrice) -> str:
    """A price in a few words, for a sentence."""
    if isinstance(price, GpuPrice):
        return f"{price.hourly.show()} an hour"
    rate = price.rates[0]
    return (
        f"{Money(rate.input_micros, price.currency).show()} input and "
        f"{Money(rate.output_micros, price.currency).show()} output for 1M tokens"
    )


def built_in_prices() -> list[tuple[str, NewPrice]]:
    """The prices in ``builtin_prices.json``. Each has a link and the day somebody read it."""
    file = resources.files("nx_engine.modules.pricing") / "builtin_prices.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    return [(entry["id"], _built_in(entry)) for entry in data["prices"]]


def _built_in(entry: dict[str, Any]) -> NewPrice:
    def optional(rate: dict[str, Any], name: str) -> int | None:
        return decimal_to_micros(rate[name]) if name in rate else None

    return NewPrice(
        item=entry.get("model") or entry["gpu"],
        path=entry["path"],
        currency=entry["currency"],
        starts_on=date.fromisoformat(entry["starts_on"]),
        read_on=date.fromisoformat(entry["read_on"]),
        source_url=entry["source_url"],
        source_note=entry["source_note"],
        rates=tuple(
            TokenRates(
                input_micros=decimal_to_micros(rate["input"]),
                output_micros=decimal_to_micros(rate["output"]),
                cached_input_micros=optional(rate, "cached_input"),
                cache_write_micros=optional(rate, "cache_write"),
                over_input_tokens=rate.get("over_input_tokens", 0),
            )
            for rate in entry.get("rates", ())
        ),
        hourly_micros=optional(entry, "hourly"),
    )

"""The real price book, on a SQLite file."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.pricing import (
    PRICES_CHANGED,
    GpuPrice,
    Pricing,
    PricingError,
    TokenMix,
    TokenPrice,
    TokenRates,
)
from nx_engine.contracts.security import AuditUnavailableError
from nx_engine.core import db
from nx_engine.core.types import PageRequest
from nx_engine.fakes.pricing import (
    SAMPLE_GPU_PRICES,
    SAMPLE_NOW,
    SAMPLE_TOKEN_PRICES,
)
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.pricing import importer
from nx_engine.modules.pricing.importer import RowState
from nx_engine.modules.pricing.models import PriceRow
from nx_engine.modules.pricing.service import (
    BookEntry,
    NewPrice,
    PriceBook,
    SameDayError,
    built_in_prices,
)
from nx_engine.modules.pricing.tests.contract_suite import PricingContractSuite

TODAY = SAMPLE_NOW.date()


@pytest.fixture
def audit() -> FakeAudit:
    return FakeAudit()


@pytest.fixture
def events() -> list[tuple[str, dict[str, object]]]:
    return []


type Make = Callable[..., PriceBook]


@pytest.fixture
def make(
    workspace: db.Database, audit: FakeAudit, events: list[tuple[str, dict[str, object]]]
) -> Make:
    """Open the price book of this workspace, with or without the prices that come with the app."""
    numbers = itertools.count(1)
    return lambda built_in=(): PriceBook(
        audit,
        now=lambda: SAMPLE_NOW,
        new_id=lambda: f"price-{next(numbers):04d}",
        publish=lambda topic, data: events.append((topic, data)),
        built_in=built_in,
    )


@pytest.fixture
def empty(make: Make) -> PriceBook:
    return make()


@pytest.fixture
def filled(make: Make) -> PriceBook:
    return make(built_in_prices())


def listed(book: PriceBook, text: str = "", withdrawn: bool = False) -> list[BookEntry]:
    return book.entries(PageRequest(limit=200), text=text, withdrawn=withdrawn).items


def as_new(price: TokenPrice | GpuPrice) -> NewPrice:
    return NewPrice(
        item=price.gpu if isinstance(price, GpuPrice) else price.model,
        path=str(price.path),
        currency=price.currency,
        starts_on=price.starts_on,
        read_on=price.read_on,
        source_url=price.source_url,
        source_note=price.source_note,
        rates=() if isinstance(price, GpuPrice) else price.rates,
        hourly_micros=price.hourly_micros if isinstance(price, GpuPrice) else None,
    )


NEW = NewPrice(
    item="made-up-model",
    path="direct:made-up",
    currency="USD",
    starts_on=date(2026, 12, 1),
    read_on=date(2026, 12, 2),
    source_url="https://example.com/made-up-prices",
    rates=(TokenRates(4_000_000, 20_000_000),),
)


class TestPriceBook(PricingContractSuite):
    @pytest.fixture
    def book(self, empty: PriceBook) -> Pricing:
        for price in SAMPLE_TOKEN_PRICES:
            empty.add(as_new(price))
        for gpu in SAMPLE_GPU_PRICES:
            empty.add(as_new(gpu))
        return empty

    def test_the_prices_are_not_sample_data(self, book: Pricing) -> None:
        assert not book.is_sample_data


def test_a_price_survives_a_restart(make: Make) -> None:
    rates = (
        TokenRates(100_000, 500_000, 0, 125_000),
        TokenRates(500_000, 2_500_000, over_input_tokens=100_000),
    )
    saved = make().add(replace(NEW, rates=rates, source_note="Contract 12"))
    again = make().get(saved.id)
    assert again == saved
    assert isinstance(again, TokenPrice) and again.rates == rates


def test_two_prices_on_the_same_day_need_a_choice(empty: PriceBook, audit: FakeAudit) -> None:
    first = empty.add(NEW)
    second = replace(NEW, rates=(TokenRates(3_000_000, 15_000_000),))
    with pytest.raises(SameDayError) as refused:
        empty.add(second)
    assert refused.value.existing == first
    assert "4.00 USD input" in refused.value.detail

    with pytest.raises(PricingError) as no_reason:
        empty.add(second, replace_id=first.id)
    assert no_reason.value.code == "pricing.reason_missing"
    assert empty.price(NEW.item, NEW.path, SAMPLE_NOW).require() == first

    chosen = empty.add(second, replace_id=first.id, reason="Typing mistake")
    assert chosen.replaces == first.id
    assert empty.price(NEW.item, NEW.path, SAMPLE_NOW).require() == chosen
    assert empty.get(first.id) == first
    assert audit.actions() == [
        "pricing.price_added",
        "pricing.price_withdrawn",
        "pricing.price_added",
    ]


def test_the_database_itself_refuses_a_second_price_for_a_day(
    empty: PriceBook, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two people save at the same moment: the look before saving finds nothing."""
    first = empty.add(NEW)
    real, calls = empty._same_day_row, itertools.count()
    monkeypatch.setattr(
        empty, "_same_day_row", lambda *start: None if next(calls) == 0 else real(*start)
    )
    with pytest.raises(SameDayError) as refused:
        empty.add(replace(NEW, rates=(TokenRates(1, 1),)))
    assert refused.value.existing == first


def test_a_withdrawn_price_opens_but_does_not_count(empty: PriceBook) -> None:
    price = empty.add(NEW)
    empty.withdraw(price.id, "Wrong model")
    assert not empty.price(NEW.item, NEW.path, SAMPLE_NOW).known
    assert empty.get(price.id) == price
    assert listed(empty) == []
    (entry,) = listed(empty, withdrawn=True)
    assert entry.withdrawn_because == "Wrong model"
    with pytest.raises(PricingError) as refused:
        empty.withdraw(price.id, "Again")
    assert refused.value.code == "pricing.price_withdrawn"


def test_confirming_a_price_takes_the_mark_away(empty: PriceBook) -> None:
    price = empty.add(replace(NEW, read_on=date(2026, 9, 1)))
    assert empty.price(NEW.item, NEW.path, SAMPLE_NOW).needs_check
    assert listed(empty)[0].needs_check
    empty.confirm(price.id, TODAY)
    assert not empty.price(NEW.item, NEW.path, SAMPLE_NOW).needs_check
    with pytest.raises(PricingError):
        empty.confirm(price.id, date(2027, 1, 1))


@pytest.mark.parametrize(
    ("wrong", "code"),
    [
        (replace(NEW, source_url=None), "source_missing"),
        (replace(NEW, source_url="our wiki"), "source_not_a_link"),
        (replace(NEW, item="  "), "item_missing"),
        (replace(NEW, rates=()), "price_kind_unclear"),
        (replace(NEW, hourly_micros=1), "price_kind_unclear"),
        (replace(NEW, read_on=date(2026, 12, 26)), "date_in_future"),
        (replace(NEW, path="own_gpu:mine"), "own_gpu_needs_hours"),
        (replace(NEW, rates=(), hourly_micros=1), "path_invalid"),
        (replace(NEW, rates=(TokenRates(1, 1, over_input_tokens=5),)), "tier_invalid"),
        (replace(NEW, currency="dollar"), "currency_invalid"),
    ],
)
def test_prices_that_nobody_could_check_are_refused(
    empty: PriceBook, wrong: NewPrice, code: str
) -> None:
    with pytest.raises(PricingError) as refused:
        empty.add(wrong)
    assert refused.value.code == f"pricing.{code}"
    assert refused.value.next_step
    assert listed(empty) == []


def test_a_private_contract_needs_no_link(empty: PriceBook) -> None:
    assert empty.add(replace(NEW, source_url=None, source_note="Contract 12")).source_url is None


def test_other_modules_hear_about_a_change(
    empty: PriceBook, events: list[tuple[str, dict[str, object]]]
) -> None:
    first = empty.add(NEW)
    second = empty.add(NEW, replace_id=first.id, reason="Test")
    empty.withdraw(second.id, "Test")
    assert events == [
        (PRICES_CHANGED, {"price_id": first.id, "replaces": None}),
        (PRICES_CHANGED, {"price_id": second.id, "replaces": first.id}),
        (PRICES_CHANGED, {"price_id": second.id, "replaces": None}),
    ]


def test_without_the_activity_log_nothing_changes(
    empty: PriceBook, audit: FakeAudit, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AuditUnavailableError("The activity log cannot be written.")

    monkeypatch.setattr(audit, "record", refuse)
    with pytest.raises(AuditUnavailableError):
        empty.add(NEW)
    assert listed(empty) == []


def test_the_list_has_pages_and_a_search(empty: PriceBook) -> None:
    for number in range(5):
        empty.add(replace(NEW, item=f"model-{number}"))
    first = empty.entries(PageRequest(limit=3))
    second = empty.entries(PageRequest(limit=3, cursor=first.next_cursor))
    entries = [*first.items, *second.items]
    items = [e.price.model for e in entries if isinstance(e.price, TokenPrice)]
    assert items == [f"model-{number}" for number in range(5)]
    assert second.next_cursor is None
    assert len(listed(empty, text="MODEL-3")) == 1
    assert listed(empty, text="%") == []
    with pytest.raises(PricingError) as refused:
        empty.entries(PageRequest(cursor="nothing"))
    assert refused.value.code == "pricing.cursor_invalid"


# The prices that come with the app


def test_every_built_in_price_has_a_link_and_the_day_it_was_read() -> None:
    prices = built_in_prices()
    assert prices
    assert len({price_id for price_id, _ in prices}) == len(prices)
    for _, price in prices:
        assert price.source_url is not None and price.source_url.startswith("https://")
        assert date(2026, 1, 1) <= price.read_on <= date.today()


def test_the_built_in_prices_give_the_blended_prices_in_the_requirements(
    filled: PriceBook,
) -> None:
    mix = TokenMix("0.8", "0.2")
    for model, path, micros in (
        ("claude-opus-5-6", "direct:anthropic", 7_200_000),
        ("claude-sonnet-5-6", "direct:anthropic", 3_600_000),
        ("openai/gpt-oss-120b", "direct:fireworks", 240_000),
        ("claude-haiku-5-5", "direct:anthropic", 180_000),
    ):
        _, blended = filled.blended(model, path, SAMPLE_NOW, mix)
        assert blended is not None and blended.exact_micros == micros


OPUS = ("claude-opus-5-6", "direct:anthropic", SAMPLE_NOW)


def test_a_built_in_price_can_be_taken_out_of_use(filled: PriceBook, make: Make) -> None:
    opus = filled.price(*OPUS).require()
    assert filled.get(opus.id) == opus
    count = len(listed(filled))
    filled.withdraw(opus.id, "We have a contract")
    again = make(built_in_prices())
    assert not again.price(*OPUS).known
    assert again.get(opus.id) == opus  # an old cost entry can still open it
    assert len(listed(again)) == count - 1
    assert len(listed(again, withdrawn=True)) == count


def test_a_built_in_price_can_be_confirmed(filled: PriceBook, make: Make) -> None:
    opus = filled.price(*OPUS).require()
    day = SAMPLE_NOW.date()
    older = [(opus.id, replace(as_new(opus), read_on=date(2026, 9, 1)))]
    assert make(older).price(*OPUS).needs_check
    make(older).confirm(opus.id, day)
    answer = make(older).price(*OPUS)
    assert not answer.needs_check
    assert answer.require().read_on == day
    assert answer.require().built_in


def test_the_users_own_price_wins_over_a_built_in_one(filled: PriceBook, empty: PriceBook) -> None:
    built_in = filled.price(*OPUS).require()
    # the user entered this price before a new version of the app brought its own for that day
    mine = replace(as_new(built_in), rates=(TokenRates(1_000_000, 2_000_000),))
    own = empty.add(mine)
    assert filled.price(*OPUS).require() == own
    assert built_in.id not in [entry.price.id for entry in listed(filled)]
    with pytest.raises(PricingError) as refused:
        filled.withdraw(built_in.id, "It is not in the list")
    assert refused.value.code == "pricing.price_not_found"


def test_replacing_a_built_in_price_needs_a_choice(filled: PriceBook) -> None:
    built_in = filled.price(*OPUS).require()
    mine = replace(as_new(built_in), rates=(TokenRates(1_000_000, 2_000_000),))
    with pytest.raises(SameDayError) as refused:
        filled.add(mine)
    assert refused.value.existing == built_in
    own = filled.add(mine, replace_id=built_in.id, reason="Our contract")
    assert filled.price(*OPUS).require() == own


# Import

HEAD = "model,gpu,path,currency,starts_on,read_on,input,output,over_input_tokens,hourly,source_url"
LINK = "https://example.com/made-up-prices"
FILE = f"""{HEAD}
made-up-a,,direct:x,USD,2026-12-01,2026-12-02,4,20,,,{LINK}
made-up-b,,direct:x,USD,2026-12-01,2026-12-02,0.5,2.5,100000,,{LINK}
made-up-b,,direct:x,USD,2026-12-01,2026-12-02,0.1,0.5,,,{LINK}
,made-up-gpu,own_gpu:x,USD,2026-12-01,2026-12-02,,,,4.29,{LINK}
"""


def test_an_import_shows_first_and_saves_later(empty: PriceBook) -> None:
    rows = importer.preview(empty, FILE, TODAY)
    assert [(row.lines, row.state) for row in rows] == [
        ((2,), RowState.NEW),
        ((3, 4), RowState.NEW),
        ((5,), RowState.NEW),
    ]
    assert listed(empty) == []
    assert len(importer.run(empty, FILE, TODAY, frozenset(), "")) == 3
    long = empty.price("made-up-b", "direct:x", SAMPLE_NOW).require()
    assert [rate.over_input_tokens for rate in long.rates] == [0, 100_000]
    states = {row.state for row in importer.preview(empty, FILE, TODAY)}
    assert states == {RowState.ALREADY_THERE}
    assert importer.run(empty, FILE, TODAY, frozenset(), "") == []


def test_an_import_asks_when_another_price_starts_on_the_same_day(empty: PriceBook) -> None:
    importer.run(empty, FILE, TODAY, frozenset(), "")
    changed = FILE.replace(",4,20,", ",3,15,").replace(",4.29,", ",5,")
    rows = importer.preview(empty, changed, TODAY)
    assert [row.state for row in rows] == [
        RowState.NEEDS_CHOICE,
        RowState.ALREADY_THERE,
        RowState.NEEDS_CHOICE,
    ]
    saved = importer.run(empty, changed, TODAY, frozenset({2}), "New list")
    assert [price.replaces is not None for price in saved] == [True]
    price = empty.price("made-up-a", "direct:x", SAMPLE_NOW).require()
    assert price.rates[0].input_micros == 3_000_000
    gpu = empty.gpu_price("made-up-gpu", "own_gpu:x", SAMPLE_NOW).require()
    assert gpu.hourly_micros == 4_290_000


@pytest.mark.parametrize(
    ("line", "word"),
    [
        (f"m,,direct:x,USD,2026-12-01,2026-12-02,,20,,,{LINK}", "input is empty"),
        (f"m,,direct:x,USD,01/12/2026,2026-12-02,4,20,,,{LINK}", "not a date"),
        (f"m,g,direct:x,USD,2026-12-01,2026-12-02,4,20,,,{LINK}", "either a model or a GPU"),
        (f"m,,direct:x,USD,2026-12-01,2026-12-02,four,20,,,{LINK}", "not an amount"),
        (f"m,,direct:x,USD,2026-12-01,2026-12-02,4,20,1e5,,{LINK}", "number of tokens"),
        (f"m,,direct:x,USD,2026-12-01,2026-12-02,4,20,,1,{LINK}", "no hourly price"),
        (f"m,,direct:x,USD,2026-12-01,2026-12-02,4,20,,,{LINK},more", "more values"),
        ("m,,direct:x,USD,2026-12-01,2026-12-02,4,20,,,", "no source"),
    ],
)
def test_one_wrong_line_stops_the_import_and_is_named(
    empty: PriceBook, line: str, word: str
) -> None:
    text = f"{FILE}{line}\n"
    refused = importer.preview(empty, text, TODAY)[-1]
    assert refused.state is RowState.REFUSED
    assert word in refused.problem
    with pytest.raises(PricingError) as error:
        importer.run(empty, text, TODAY, frozenset(), "")
    assert "line 6" in error.value.detail
    assert listed(empty) == []


def test_a_file_from_a_spreadsheet_with_semicolons(empty: PriceBook) -> None:
    text = "\ufeff" + FILE.replace(",", ";").replace("\n", "\r\n")
    assert all(row.state is RowState.NEW for row in importer.preview(empty, text, TODAY))


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "import_columns"),
        ("model,price\nx,1\n", "import_columns"),
        (f"{HEAD}\n", "import_empty"),
        (f'{HEAD}\n"open quote', "import_not_csv"),
    ],
)
def test_a_file_that_is_not_a_price_list(empty: PriceBook, text: str, code: str) -> None:
    with pytest.raises(PricingError) as refused:
        importer.preview(empty, text, TODAY)
    assert refused.value.code == f"pricing.{code}"


def test_the_template_has_the_right_columns(empty: PriceBook) -> None:
    with pytest.raises(PricingError) as refused:
        importer.preview(empty, importer.template(), TODAY)
    assert refused.value.code == "pricing.import_empty"


def test_times_come_back_in_utc(empty: PriceBook) -> None:
    price = empty.add(NEW)
    with db.read_session() as session:
        row = session.get(PriceRow, price.id)
        assert row is not None
        assert row.created_at == datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
        assert row.created_at.tzinfo is UTC


# The routes


def test_the_routes_of_the_price_book(client: TestClient) -> None:
    url = "/api/v1/pricing"
    today = datetime.now(UTC).date().isoformat()
    body = {
        "item": "made-up-model",
        "path": "direct:made-up",
        "currency": "USD",
        "starts_on": today,
        "read_on": today,
        "source_url": LINK,
        "rates": [{"input": "4", "output": "20", "cached_input": "0.2"}],
    }
    added = client.post(f"{url}/prices", json=body)
    assert added.status_code == 201, added.text
    price = added.json()
    assert price["rates"][0]["input"] == {"amount_micros": "4000000", "currency": "USD"}
    assert price["rates"][0]["cache_write"] is None

    query = {"model": "made-up-model", "path": "direct:made-up"}
    mix = {"input_share": "0.8", "output_share": "0.2"}
    blended = client.get(f"{url}/blended", params={**query, **mix}).json()
    assert blended["per_million"] == {"amount_micros": "7200000", "currency": "USD"}
    assert blended["price"]["id"] == price["id"]

    wrong = client.get(f"{url}/blended", params={**query, **mix, "output_share": "0.3"})
    assert wrong.status_code == 422
    assert "110%" in wrong.json()["detail"]

    unknown = client.get(f"{url}/blended", params={**query, **mix, "model": "other"}).json()
    assert unknown["status"] == "unknown"
    assert unknown["per_million"] is None

    again = client.post(f"{url}/prices", json={**body, "rates": [{"input": "3", "output": "15"}]})
    assert again.status_code == 409
    assert again.json()["code"] == "pricing.price_same_day"
    assert "4.00 USD input" in again.json()["detail"]

    start = {**query, "item": "made-up-model", "starts_on": today, "kind": "token"}
    assert client.get(f"{url}/same-day", params=start).json()["price"]["id"] == price["id"]
    assert client.get(f"{url}/same-day", params={**start, "kind": "gpu"}).json() == {"price": None}

    done = client.post(f"{url}/prices/{price['id']}/withdraw", json={"reason": "Test"})
    assert done.status_code == 200
    entry = client.get(f"{url}/prices/{price['id']}").json()
    assert entry["withdrawn_because"] == "Test"
    items = client.get(f"{url}/prices", params={"text": "made-up"}).json()["items"]
    assert items == []


def test_the_own_gpu_route_gives_the_monthly_cost_in_the_requirements(client: TestClient) -> None:
    params = {
        "gpu": "nvidia-h100-sxm5",
        "path": "own_gpu:modal",
        "gpu_count": "2",
        "hours": "730",
        "tokens": "20000000000",
        "on": "2026-12-25",
    }
    answer = client.get("/api/v1/pricing/own-gpu", params=params).json()
    assert answer["total"] == {"amount_micros": "6263400000", "currency": "USD"}
    assert answer["per_million"] == {"amount_micros": "313170", "currency": "USD"}


def test_the_import_routes(client: TestClient) -> None:
    url = "/api/v1/pricing"
    assert client.get(f"{url}/import-template").json()["text"].startswith("model,gpu,path")
    rows = client.post(f"{url}/import-preview", json={"text": FILE}).json()["rows"]
    assert [row["state"] for row in rows] == ["new", "new", "new"]
    assert client.post(f"{url}/imports", json={"text": FILE}).json() == {"saved": 3}
    refused = client.post(f"{url}/imports", json={"text": FILE.replace(",20,", ",x,")})
    assert refused.status_code == 422
    assert "line 2" in refused.json()["detail"]

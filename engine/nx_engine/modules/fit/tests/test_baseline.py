"""A cost baseline is frozen with its date, and nobody can change it (#66, FIT-7)."""

from __future__ import annotations

import time
from datetime import timedelta
from fractions import Fraction

import pytest
import sqlalchemy as sa

from nx_engine.contracts.catalogue import Fact
from nx_engine.contracts.fit import BASELINE_FROZEN, Fit
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.core import db, events, registry
from nx_engine.fakes.fit import NEW_LINE_ID, FakeFit
from nx_engine.fakes.projects import ARCHIVED_LINE_ID, CLAIMS_LINE_ID
from nx_engine.modules.fit.line import FitOfALine
from nx_engine.modules.fit.models import BaselineRow
from nx_engine.modules.fit.tests.test_estimate import OPUS
from nx_engine.modules.fit.tests.test_watch import Watched, line, models, new
from nx_engine.modules.fit.tests.world import URL

__all__ = ["line", "new"]


def test_a_baseline_keeps_the_inputs_the_price_and_the_day(line: Watched) -> None:
    before = line.get("/baselines")
    assert before["items"] == []
    answer = line.freeze()
    assert answer.status_code == 201, answer.text
    found = answer.json()
    assert (found["number"], found["reason"], found["frozen_by"]) == (1, "", "Local user")
    assert found["content"] == before["proposal"]
    content = found["content"]
    assert (content["replaces"], content["volume"]) == (OPUS, "2000000000")
    assert content["price"]["read_on"] == str(line.now.date())
    assert content["cost_per_month"] == {"amount_micros": "14400000000", "currency": "USD"}
    assert content["volume_note"] == "It was entered by hand"
    entry = registry.get(Security).audit.search(AuditFilter(action="fit.baseline_frozen")).entries
    assert [one.object_id for one in entry] == [found["id"]]


def test_the_other_modules_get_exact_rates(line: Watched) -> None:
    line.price("7.20")
    line.freeze()
    fit = registry.get(Fit)
    baseline = fit.baseline(CLAIMS_LINE_ID)
    assert baseline is not None and baseline == fit.baselines(CLAIMS_LINE_ID)[0]
    assert (baseline.input_micros, baseline.output_micros) == (7_200_000, 7_200_000)
    cost = baseline.cost_in_picos(input_tokens=1_000_001, cached_tokens=0, output_tokens=1)
    assert Fraction(cost, 1_000_000) == Fraction(7_200_000 * 1_000_002, 1_000_000)
    with pytest.raises(ValueError, match="cached_tokens"):
        baseline.cost_in_picos(input_tokens=1, cached_tokens=2, output_tokens=0)


def test_cached_input_counts_at_its_own_rate_or_at_the_full_one() -> None:
    sample = FakeFit().baseline(CLAIMS_LINE_ID)
    assert sample is not None
    cost = sample.cost_in_picos(input_tokens=10, cached_tokens=4, output_tokens=2)
    assert cost == 6 * 1_000_000 + 4 * 100_000 + 2 * 4_000_000
    assert FakeFit().baseline(NEW_LINE_ID) is None


def test_a_frozen_baseline_cannot_be_changed(line: Watched) -> None:
    line.freeze()
    with (
        pytest.raises(sa.exc.DBAPIError, match="a frozen baseline never changes"),
        db.session() as session,
    ):
        session.execute(sa.update(BaselineRow).values(reason="Another one"))
    # and no route offers it
    path = f"{URL}/baselines/{line.get('/baselines')['items'][0]['id']}"
    for method in ("PUT", "PATCH", "DELETE", "POST"):
        assert line.client.request(method, path, json={}).status_code in (404, 405)


def test_a_newer_baseline_needs_a_reason_and_the_old_one_stays(line: Watched) -> None:
    first = line.freeze().json()
    refused = line.freeze("  ")
    assert (refused.status_code, refused.json()["code"]) == (422, "fit.baseline_reason_needed")
    heard: list[str] = []
    stop = events.subscribe(
        [BASELINE_FROZEN], lambda group: heard.extend(event.data["baseline_id"] for event in group)
    )
    line.price("3.00")
    line.estimate(volume="3000000000")
    second = line.freeze("The task has twice as many letters now.").json()
    for _ in range(100):  # events come from another thread
        if heard:
            break
        time.sleep(0.02)
    stop()
    assert heard == [second["id"]]
    assert (second["number"], second["reason"]) == (2, "The task has twice as many letters now.")
    assert second["content"]["cost_per_month"]["amount_micros"] == "9000000000"
    items = line.get("/baselines")["items"]
    assert [one["id"] for one in items] == [second["id"], first["id"]]
    assert items[1]["content"] == first["content"]
    assert items[1]["notes"] == [
        "The price of claude-opus-5-6 has changed since then. The baseline keeps the price of its day."
    ]
    newest = registry.get(Fit).baseline(CLAIMS_LINE_ID)
    assert newest is not None and newest.id == second["id"]


def test_a_baseline_stays_valid_when_its_model_no_longer_exists(line: Watched) -> None:
    content = line.freeze().json()["content"]
    ended = line.now.date() - timedelta(days=1)
    models(line, retires_on=Fact(value=ended))
    price = registry.get(Pricing).price(OPUS["model"], OPUS["path"], line.now).require()
    url = f"/api/v1/pricing/prices/{price.id}/withdraw"
    assert line.client.post(url, json={"reason": "Made up."}).status_code == 200
    while (
        found := registry.get(Pricing).price(OPUS["model"], OPUS["path"], line.now)
    ).price is not None:
        url = f"/api/v1/pricing/prices/{found.price.id}/withdraw"
        assert line.client.post(url, json={"reason": "Made up."}).status_code == 200
    [item] = line.get("/baselines")["items"]
    assert item["content"] == content
    gone, no_price = item["notes"]
    assert gone.startswith(
        f"The provider ended {OPUS['model']} on {ended}. The baseline still counts"
    )
    assert no_price.startswith("The price book has no price for claude-opus-5-6 today.")
    baseline = registry.get(Fit).baseline(CLAIMS_LINE_ID)
    assert baseline is not None and baseline.cost_per_month.micros == 14_400_000_000


def test_without_a_volume_or_an_estimate_it_says_what_is_missing(new: Watched) -> None:
    found = new.get("/baselines")
    assert (found["proposal"], found["items"]) == (None, [])
    assert "none" in found["why_not"] and found["next_step"]
    assert new.freeze().json()["code"] == "fit.baseline_needs_estimate"
    new.estimate(volume=None)
    assert new.freeze().json()["detail"] == "The estimate does not say the volume."
    new.estimate(replaces={"model": "sample-unpriced", "path": "direct:sample"})
    refused = new.freeze()
    assert (refused.status_code, refused.json()["code"]) == (409, "fit.baseline_incomplete")
    assert registry.get(Fit).baseline(CLAIMS_LINE_ID) is None


def test_an_archived_line_gets_no_baseline(new: Watched) -> None:
    refused = new.client.post(f"{URL}/baselines", json={"line_id": ARCHIVED_LINE_ID})
    assert refused.status_code == 409


def test_a_baseline_goes_with_its_line(line: Watched) -> None:
    line.freeze()
    part = FitOfALine(line.service.comparisons)
    assert ("frozen cost baselines", 1) in [
        (one.kind, one.count) for one in part.holdings(CLAIMS_LINE_ID)
    ]
    part.delete_line(CLAIMS_LINE_ID)
    assert line.get("/baselines")["items"] == []

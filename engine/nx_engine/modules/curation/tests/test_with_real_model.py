"""Measures the hit rate of a real model on the made-up labelled documents.

It needs a model server that speaks like OpenAI, so it does not run by itself:

    NX_MODEL_URL=http://127.0.0.1:18080/v1 NX_MODEL_NAME=qwen3-4b \
        uv run pytest engine/nx_engine/modules/curation/tests/test_with_real_model.py -s

The questions go through the real `llm` module. The documents are made up and tidy, so the
numbers say little about the documents of a real company.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.curation.api_categories import HitRate, _rate
from nx_engine.modules.curation.categories import NewCategory
from nx_engine.modules.curation.classification import ClassifySettings
from nx_engine.modules.curation.runs import RunState
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT
from .test_api_privacy import ok

FIXTURES = Path(__file__).parents[5] / "fixtures" / "curation" / "categories"
ADDRESS = os.environ.get("NX_MODEL_URL", "")
NAME = os.environ.get("NX_MODEL_NAME", "")
MODEL = "model-under-test"


def show(rate: HitRate) -> str:
    if rate.share is None or rate.low is None or rate.high is None:
        return "not measured"
    return f"{rate.right} of {rate.total} ({rate.low:.0%} to {rate.high:.0%})"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The real `llm` module runs too. `depends_on` allows curation to call it."""
    return replace(settings, enable_modules=settings.enable_modules | {"llm"})


@pytest.mark.timeout(3600)
@pytest.mark.skipif(not ADDRESS, reason="needs a model server, see the top of this file")
def test_hit_rate(client: TestClient, service: CurationService, sources: FakeSources) -> None:
    registry.current().provide(Catalogue, FakeCatalogue([make_model(MODEL)]))
    connection = {
        "name": "Local server",
        "kind": "compatible",
        "base_url": ADDRESS,
        "max_parallel": 2,
        "models": [{"model_id": MODEL, "service_name": NAME}],
        "allow_address": True,
        "internal": True,
    }
    ok(client.post("/api/v1/llm/connections", json=connection), 201)

    categories = json.loads((FIXTURES / "categories.json").read_text("utf-8"))
    service.categories.add(PROJECT, [NewCategory(**item) for item in categories])
    ids = {row.name: row.id for row in service.categories.active(PROJECT)}
    names = {value: key for key, value in ids.items()}
    truth = {}
    for text in (FIXTURES / "documents.jsonl").read_text("utf-8").splitlines():
        item = json.loads(text)
        lines = [Line(paragraph) for paragraph in item["paragraphs"]]
        document = sources.add(item["name"], lines, languages=(item["language"],))
        truth[document.id] = item

    service.classification.save_settings(PROJECT, ClassifySettings(MODEL, 0.7))
    started = time.monotonic()
    run = service.runs.wait(service.start_classification(PROJECT).id, seconds=3600)
    assert run.state == RunState.SUCCEEDED, run.error
    seconds = time.monotonic() - started

    page = service.classification.documents(PROJECT, PageRequest(limit=200))
    rows = {row.document_id: row for row in page.items}
    print(f"\n{NAME}: {len(rows)} documents in {seconds:.0f} s, {run.result}")
    for name in [*ids, None]:
        here = [key for key, item in truth.items() if item["category"] == name]
        said = [key for key, row in rows.items() if row.first_category_id == ids.get(name or "")]
        both = len(set(here) & set(said))
        print(
            f"  {name or 'No category':<20} belongs here: {show(_rate(both, len(here))):<26}"
            f" app said so: {show(_rate(both, len(said)))}"
        )
    sure = [key for key, row in rows.items() if row.category_id is not None]
    right = [key for key in sure if names[rows[key].category_id or ""] == truth[key]["category"]]
    print(f"  Above the limit: {show(_rate(len(right), len(sure)))}")
    for key, item in truth.items():
        row = rows[key]
        got = names.get(row.first_category_id or "")
        if got != item["category"] or row.category_id is None:
            print(
                f"  {item['name']} ({item['kind']}): wanted {item['category']}, got {got}, "
                f"{row.confidence}, {row.review_reason}. {row.reason}"
            )
    assert len(rows) == len(truth)

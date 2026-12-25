"""Measures with real models: the hit rate for categories, a draft of the concept map, and copies
with the same meaning.

It needs model servers that speak like OpenAI, so it does not run by itself:

    NX_MODEL_URL=http://127.0.0.1:18080/v1 NX_MODEL_NAME=qwen3-4b \
        uv run pytest engine/nx_engine/modules/curation/tests/test_with_real_model.py -s

`NX_EMBEDDING_URL` names a server with the embedding model of the app, for the second one.

The questions go through the real `llm` module. The documents are made up and tidy, so the
numbers say little about the documents of a real company.
"""

from __future__ import annotations

import itertools
import json
import os
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.sources import PassageKind
from nx_engine.core import db, registry
from nx_engine.core.settings import Settings
from nx_engine.core.types import PageRequest
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.curation.api_categories import HitRate, _rate
from nx_engine.modules.curation.categories import NewCategory
from nx_engine.modules.curation.classification import ClassifySettings
from nx_engine.modules.curation.concept_map import Entry, EntryFilter
from nx_engine.modules.curation.concepts.terms import EntryKind
from nx_engine.modules.curation.duplicates import DuplicateSettings
from nx_engine.modules.curation.map_runs import MapSettings
from nx_engine.modules.curation.models import VectorRow
from nx_engine.modules.curation.runs import RunKind
from nx_engine.modules.curation.service import CurationService

from . import known_map
from .conftest import PROJECT
from .test_api_privacy import ok
from .test_chunks import cut_all, sort_all
from .test_duplicates import FIXTURES as COPIES
from .test_duplicates import load_fixture

FIXTURES = Path(__file__).parents[5] / "fixtures" / "curation" / "categories"
ADDRESS = os.environ.get("NX_MODEL_URL", "")
NAME = os.environ.get("NX_MODEL_NAME", "")
EMBEDDING_ADDRESS = os.environ.get("NX_EMBEDDING_URL", "")
EMBEDDING_MODEL = "qwen3-embedding-0.6b"
MODEL = "model-under-test"


def show(rate: HitRate) -> str:
    if rate.share is None or rate.low is None or rate.high is None:
        return "not measured"
    return f"{rate.right} of {rate.total} ({rate.low:.0%} to {rate.high:.0%})"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The real `llm` module runs too, with a stand-in for the catalogue."""
    return replace(
        settings,
        enable_modules=settings.enable_modules | {"llm"},
        disable_modules=settings.disable_modules | {"catalogue"},
    )


def connect(client: TestClient, address: str, model_id: str, service_name: str) -> None:
    catalogue = registry.get(Catalogue)
    assert isinstance(catalogue, FakeCatalogue)
    catalogue.models = {model_id: make_model(model_id)}
    connection = {
        "name": "Local server",
        "kind": "compatible",
        "base_url": address,
        "max_parallel": 2,
        "models": [{"model_id": model_id, "service_name": service_name}],
        "allow_address": True,
        "internal": True,
    }
    ok(client.post("/api/v1/llm/connections", json=connection), 201)


@pytest.mark.timeout(3600)
@pytest.mark.skipif(not ADDRESS, reason="needs a model server, see the top of this file")
def test_hit_rate(client: TestClient, service: CurationService, sources: FakeSources) -> None:
    connect(client, ADDRESS, MODEL, NAME)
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
    run = service.runs.now(RunKind.CLASSIFY, PROJECT)
    seconds = time.monotonic() - started

    page = service.classification.documents(PROJECT, PageRequest(limit=200))
    rows = {row.document_id: row for row in page.items}
    print(f"\n{NAME}: {len(rows)} documents in {seconds:.0f} s, {run.counts}")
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


@pytest.mark.timeout(600)
@pytest.mark.skipif(not EMBEDDING_ADDRESS, reason="needs an embedding server, see the top")
def test_planted_copies(client: TestClient, service: CurationService, sources: FakeSources) -> None:
    connect(client, EMBEDDING_ADDRESS, EMBEDDING_MODEL, EMBEDDING_MODEL)
    documents = load_fixture(sources)
    names = {document.id: key for key, document in documents.items()}
    planted = {
        frozenset((pair["one"], pair["two"])): pair["kind"]
        for pair in json.loads((COPIES / "pairs.json").read_text("utf-8"))
    }
    service.duplicates.save_settings(PROJECT, DuplicateSettings(across_languages=True))
    service.runs.now(RunKind.DUPLICATES, PROJECT)
    report = service.duplicates.report(PROJECT)
    assert report is not None and report.meaning_skipped is None, report
    print(f"\n{len(documents)} documents, {report}")

    # The likeness of every pair, planted or not, to choose a limit.
    with db.read_session() as session:
        vectors = {
            names[row.document_id]: np.frombuffer(row.data, dtype="<f2").astype(np.float32)
            for row in session.scalars(sa.select(VectorRow))
        }
    likes: dict[str, list[tuple[float, str]]] = {}
    for one, two in itertools.combinations(sorted(vectors), 2):
        kind = planted.get(frozenset((one, two)), "no copy")
        likes.setdefault(kind, []).append((float(vectors[one] @ vectors[two]), f"{one}/{two}"))
    for kind, values in likes.items():
        values.sort()
        low, high = values[0], values[-1]
        if len(values) < 5:
            print("   ", ", ".join(f"{pair} {like:.3f}" for like, pair in values))
        print(
            f"  {kind:<12} {len(values):>4} pairs, {low[0]:.3f} {low[1]} to {high[0]:.3f} {high[1]}"
        )

    for meaning in (0.8, 0.85, 0.9):
        service.duplicates.save_settings(PROJECT, DuplicateSettings(meaning=meaning))
        groups = service.duplicates.cluster_of(list(names))
        together: dict[str, list[int]] = {}
        for one, two in itertools.combinations(documents, 2):
            kind = planted.get(frozenset((one, two)), "no copy")
            group = groups.get(documents[one].id)
            same = group is not None and group == groups.get(documents[two].id)
            together.setdefault(kind, []).append(same)
        found = ", ".join(f"{kind} {sum(v)} of {len(v)}" for kind, v in sorted(together.items()))
        print(f"  In one group at {meaning}: {found}")


@pytest.mark.timeout(3600)
@pytest.mark.skipif(not ADDRESS, reason="needs a model server, see the top of this file")
def test_precision_and_recall_of_a_concept_map(
    client: TestClient, service: CurationService, sources: FakeSources
) -> None:
    connect(client, ADDRESS, MODEL, NAME)
    texts = known_map.passages()
    ids = []
    for name in dict.fromkeys(it["document"] for it in texts):
        lines = []
        for it in texts:
            if it["document"] == name:
                lines += [Line(it["heading"], PassageKind.HEADING, level=1), Line(it["text"])]
        ids.append(sources.add(name, lines, languages=("en",)).id)
    sort_all(service, ids)
    # Each passage has a heading of its own, so each one becomes a chunk.
    cut_all(service, size=150, overlap=0, smallest=0)
    service.map_runs.save_settings(PROJECT, MapSettings(MODEL))
    assert service.map_runs.plan(PROJECT).passages == len(texts)

    started = time.monotonic()
    counts = service.runs.now(RunKind.MAP_DRAFT, PROJECT).counts
    print(f"\n{NAME}: {len(texts)} passages in {time.monotonic() - started:.0f} s, {dict(counts)}")
    page = service.concept_map.page_of(PROJECT, EntryFilter(), PageRequest(limit=200))
    assert page.next_cursor is None
    of_kind: dict[str, list[Entry]] = {kind: [] for kind in EntryKind}
    for entry in page.items:
        of_kind[entry.row.kind].append(entry)
    result = known_map.score(
        [it.row.text for it in of_kind[EntryKind.TERM]],
        [(it.term.text, it.row.text) for it in of_kind[EntryKind.SYNONYM] if it.term],
        [
            (it.term.text, it.row.link_kind or "", it.target.text)
            for it in of_kind[EntryKind.LINK]
            if it.term and it.target
        ],
        known_map.known_map(),
    )
    for what, score in result.items():
        print(f"  {what:<22} {score}")
        print(f"    wrong or not known: {', '.join(score.wrong)}")
        print(f"    missed: {', '.join(score.missed)}")
    double = {it.row.text for it in of_kind[EntryKind.TERM] if it.same_name}
    print(f"  two meanings: {sorted(double)}, circles: {len(service.concept_map.loops(PROJECT))}")
    assert result["terms"].right > 0

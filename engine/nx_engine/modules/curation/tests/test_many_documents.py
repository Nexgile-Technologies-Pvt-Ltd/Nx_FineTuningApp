"""How long looking for copies takes. The real size runs only when somebody asks for it:

    NX_DOCUMENTS=50000 uv run pytest engine/nx_engine/modules/curation/tests/test_many_documents.py -s

The documents are made up, with 400 words each. The vectors are random numbers of the real
size, so the time of the embedding model itself is not part of the result.
"""

from __future__ import annotations

import hashlib
import os
import random
import time
from typing import Any

import numpy as np
import pytest

from nx_engine.contracts.curation import ChunkFilter
from nx_engine.contracts.llm import EmbedResult, Llm, Usage
from nx_engine.contracts.sources import Document, Sources
from nx_engine.core import registry
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.curation.categories import NewCategory
from nx_engine.modules.curation.runs import RunState
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT
from .test_duplicates import spell

COUNT = int(os.environ.get("NX_DOCUMENTS", "400"))
DIMENSIONS = 1024


class RandomVectors(FakeLlm):
    def embed(self, texts: Any, **kwargs: Any) -> EmbedResult:
        def vector(text: str) -> tuple[float, ...]:
            seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "little")
            return tuple(np.random.default_rng(seed).normal(size=DIMENSIONS).tolist())

        return EmbedResult(
            vectors=tuple(vector(text) for text in texts),
            model_id="random",
            model_version="1",
            dimensions=DIMENSIONS,
            usage=Usage(),
            sample_data=True,
        )


class ManySources(FakeSources):
    """The stand-in compares each document with every other one to find equal files.

    That is not part of curation, and it would take hours for 50,000 documents.
    """

    def _with_locations(self, document: Document) -> Document:
        return document


@pytest.mark.timeout(3600)
def test_time_and_completeness(service: CurationService) -> None:
    sources = ManySources(samples=False)
    registry.current().provide(Sources, sources)
    registry.current().provide(Llm, RandomVectors())
    chance = random.Random(5)
    vocabulary = [spell(number) for number in range(1000, 21_000)]  # no real short words
    frame = " ".join(chance.choices(vocabulary, k=80))
    texts: list[list[str]] = []
    copies = 0
    for number in range(COUNT):
        if number % 20 == 7:  # the same text again
            paragraphs, copies = texts[number - 7], copies + 1
        elif number % 20 == 13:  # six other words
            words = " ".join(texts[number - 11]).split()
            for place in chance.sample(range(len(words)), 6):
                words[place] = chance.choice(vocabulary)
            paragraphs, copies = [" ".join(words)], copies + 1
        else:
            words = chance.choices(vocabulary, k=400)
            paragraphs = [" ".join(words[at : at + 80]) for at in range(0, 400, 80)]
            if number % 10 == 4:  # a form
                paragraphs[0] = frame
        texts.append(paragraphs)
        sources.add(f"{number}.pdf", [Line(paragraph) for paragraph in paragraphs])

    # The check for personal data comes before every other step, and has a time of its own.
    started = time.monotonic()
    service.runs.wait(service.start_privacy_check(PROJECT).id, seconds=3600)
    print(f"\n{COUNT:,} documents checked for personal data in {time.monotonic() - started:.0f} s")

    started = time.monotonic()
    run = service.runs.wait(service.start_duplicates(PROJECT).id, seconds=3600)
    seconds = time.monotonic() - started
    assert run.state == RunState.SUCCEEDED, run.error
    totals = service.duplicates.totals(PROJECT)
    report = service.duplicates.report(PROJECT)
    assert report is not None
    print(f"{COUNT:,} documents compared in {seconds:.0f} s: {report.seconds}, {dict(totals)}")
    assert totals["suggested"] == copies
    assert totals["look"] == 0

    started = time.monotonic()
    service.duplicates.remove_suggested(PROJECT, service.duplicates.state(PROJECT))
    print(f"Removed {copies:,} copies in {time.monotonic() - started:.0f} s")
    assert len(service.duplicates.removed(PROJECT)) == copies

    # Everything that is left gets a category from a folder rule, and is cut.
    (category,) = service.categories.add(PROJECT, [NewCategory("Everything")])
    service.categories.set_folder_rules(PROJECT, [("", category.id)])
    started = time.monotonic()
    service.runs.wait(service.start_classification(PROJECT).id, seconds=3600)
    print(f"Sorted by a folder rule in {time.monotonic() - started:.0f} s")
    for again in ("Cut", "Nothing new to cut"):
        started = time.monotonic()
        run = service.runs.wait(service.start_chunks(PROJECT).id, seconds=3600)
        assert run.state == RunState.SUCCEEDED, run.error
        print(f"{again}: {run.result['chunks']:,} chunks in {time.monotonic() - started:.0f} s")
    started = time.monotonic()
    state = service.chunks.state(PROJECT)
    assert state is not None
    assert (state.documents, state.to_cut) == (COUNT - copies, 0)
    print(f"Compared all chunks with today in {time.monotonic() - started:.1f} s")
    started = time.monotonic()
    page = service.list_chunks(ChunkFilter(PROJECT, limit=200))
    print(f"Read {len(page.items)} chunks in {time.monotonic() - started:.2f} s")

"""The contract, checked on the fake. The real module joins with E08.1."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from nx_engine.contracts.sources import (
    DocumentFilter,
    DocumentState,
    PassageKind,
    Sources,
    iter_documents,
)
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.sources.tests.contract_checks import CONTRACT_CHECKS


@pytest.mark.parametrize("check", CONTRACT_CHECKS, ids=lambda check: check.__name__)
def test_fake_keeps_the_contract(check: Callable[[Sources], None]) -> None:
    check(FakeSources())


def test_every_sample_is_labelled() -> None:
    for doc in iter_documents(FakeSources(), DocumentFilter(states=())):
        assert doc.name.startswith("SAMPLE")
        assert doc.source_name.startswith("SAMPLE")


def test_samples_have_what_curation_and_lineage_need() -> None:
    fake = FakeSources()
    policy = fake.list_documents(DocumentFilter(folder="Policies")).items[0]
    text = fake.get_text(policy.id)
    table = next(passage for passage in text.passages if passage.table)
    assert table.table is not None
    assert table.table.header_rows == 1
    assert table.heading_path == ("SAMPLE claims policy", "2 Limits")
    assert any(passage.repeated for passage in text.passages)
    assert policy.version == 2
    assert "60 days" in fake.get_text(policy.id, version=1).text
    assert "90 days" in text.text


def test_samples_appear_in_every_project() -> None:
    documents = list(iter_documents(FakeSources(), DocumentFilter(project_id="any project")))
    assert documents
    assert {doc.project_id for doc in documents} == {"any project"}


def test_own_documents_for_tests() -> None:
    fake = FakeSources(samples=False)
    assert fake.list_documents().items == ()
    doc = fake.add("a.pdf", [Line("Top", PassageKind.HEADING, level=1), Line("Text", page=2)])
    assert fake.get_text(doc.id).passages[1].heading_path == ("Top",)
    assert fake.get_page(doc.id, 2).text == "Text"
    fake.set_state(doc.id, DocumentState.EXCLUDED, "Not needed.")
    assert fake.list_documents().items == ()

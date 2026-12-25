"""The contract, checked on the fake and on the real module."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from nx_engine.contracts.sources import (
    DocumentFilter,
    DocumentState,
    PassageKind,
    Sources,
    iter_documents,
)
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.contract_checks import CONTRACT_CHECKS
from nx_engine.modules.sources.tests.standins import World


@pytest.fixture
def real_module(tmp_path: Path) -> Sources:
    """The real service with real files, and a simple parser in place of Docling."""
    world = World()
    files: dict[str, bytes] = {
        "Policies/claims.txt": b"# Scope\nAll claims.\f# Limits\nUp to 1,000.",
        "Policies/copy of claims.txt": b"# Scope\nAll claims.\f# Limits\nUp to 1,000.",
        "notes.txt": b"One line.\nAnother line.",
        "faded.txt": b"confidence 0.41\nTh1s is h8rd to read.",
        "withdrawn.txt": b"# Old notice\nNo longer valid.",
        "locked.pdf": samples.pdf(password="x"),
        "report.pdf": samples.pdf(["First page.", "Second page."]),
    }
    for name, data in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(data)
    source = world.service.create_source(
        "project-1", "Made-up folder", "local_folder", {"folder": str(tmp_path)}
    )
    world.service.start_sync(source.id)
    world.work()
    (tmp_path / "withdrawn.txt").unlink()
    world.service.start_sync(source.id)
    world.work()
    return world.service


@pytest.mark.parametrize("check", CONTRACT_CHECKS, ids=lambda check: check.__name__)
def test_fake_keeps_the_contract(check: Callable[[Sources], None]) -> None:
    check(FakeSources())


@pytest.mark.parametrize("check", CONTRACT_CHECKS, ids=lambda check: check.__name__)
def test_real_module_keeps_the_contract(
    check: Callable[[Sources], None], real_module: Sources
) -> None:
    check(real_module)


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

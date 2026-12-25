"""The file that is installed with the app: every fact has a link and a date."""

from __future__ import annotations

import copy
import json
import socket
from dataclasses import fields
from datetime import date
from importlib import resources
from typing import Any

import pytest

from nx_engine.contracts.catalogue import (
    Fact,
    LicenceClass,
    ModelEntry,
    ModelKind,
    ModelUse,
    Purpose,
)
from nx_engine.modules.catalogue.gate import terms_of
from nx_engine.modules.catalogue.installed import (
    CatalogueFileError,
    InstalledCatalogue,
    load_installed,
    read_catalogue,
)

from .support import MISTRAL_MEDIUM, World


@pytest.fixture(scope="module")
def installed() -> InstalledCatalogue:
    return load_installed()


@pytest.fixture
def raw() -> dict[str, Any]:
    text = resources.files("nx_engine.modules.catalogue").joinpath("data", "catalogue.json")
    data: dict[str, Any] = json.loads(text.read_text("utf-8"))
    return copy.deepcopy(data)


def _facts(entry: ModelEntry) -> dict[str, Fact[Any]]:
    values = {field.name: getattr(entry, field.name) for field in fields(entry)}
    return {name: value for name, value in values.items() if isinstance(value, Fact)}


def test_every_known_fact_has_a_link_and_a_date(installed: InstalledCatalogue) -> None:
    for entry in installed.entries.values():
        for name, fact in _facts(entry).items():
            if fact.known:
                assert (fact.source_url or "").startswith("https://"), (entry.id, name)
                assert fact.read_on, (entry.id, name)
                assert fact.read_on <= installed.released_on
        for licence in terms_of(entry):
            assert licence.url.startswith("https://"), entry.id
            assert licence.read_on <= installed.released_on
            assert licence.summary, entry.id


def test_an_unknown_fact_says_unknown(installed: InstalledCatalogue) -> None:
    entry = installed.entries["claude-opus-5-6"]
    assert not entry.parameters.known
    assert str(entry.parameters) == "unknown"


def test_the_facts_are_there_for_every_open_model(
    installed: InstalledCatalogue,
) -> None:
    for entry in installed.entries.values():
        assert entry.publisher.known
        assert entry.origin_country.known
        assert entry.context_length.known
        assert terms_of(entry)
        if entry.kind is ModelKind.OPEN_WEIGHTS and entry.id != MISTRAL_MEDIUM:
            assert entry.parameters.known, entry.id
            assert entry.download_bytes.known, entry.id
            assert entry.revision is not None
            assert len(entry.revision) == 40
            assert entry.architecture is not None


def test_default_teachers_are_open_and_permissive(installed: InstalledCatalogue) -> None:
    for model_id in installed.default_teachers:
        entry = installed.entries[model_id]
        assert entry.kind is ModelKind.OPEN_WEIGHTS
        assert entry.use is ModelUse.CHAT
        assert all(item.licence_class is LicenceClass.PERMISSIVE for item in terms_of(entry))
    assert installed.entries[installed.default_embedding].use is ModelUse.EMBEDDING


def test_a_fact_without_a_link_is_refused(raw: dict[str, Any]) -> None:
    del raw["models"][0]["parameters"]["source_url"]
    with pytest.raises(CatalogueFileError, match="no link"):
        read_catalogue(raw)


def test_a_file_of_a_newer_app_is_refused(raw: dict[str, Any]) -> None:
    raw["format"] = 99
    with pytest.raises(CatalogueFileError, match="99"):
        read_catalogue(raw)


def test_a_model_that_is_there_twice_is_refused(raw: dict[str, Any]) -> None:
    raw["models"].append(raw["models"][0])
    with pytest.raises(CatalogueFileError, match="twice"):
        read_catalogue(raw)


def test_offline_the_catalogue_works_and_shows_its_date(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_network(*_: object, **__: object) -> None:
        raise OSError("The test has no network.")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    catalogue = world.open()
    assert catalogue.installed.released_on == date(2026, 12, 25)
    assert len(catalogue.list_models()) > 20
    assert catalogue.licence_check("granite-4.2-3b", Purpose.BASE).allowed

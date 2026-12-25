"""TRN-10: the training software of the cluster, from the makers or from a file. #141.

The software is a tiny made-up pack."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from nx_engine.contracts.compute import ComputeError, PackError, PackMissingError
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.compute.cluster.supply import Supply
from nx_engine.modules.compute.packs.bundle import write_bundle
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manifest import SignedManifest
from nx_engine.modules.compute.tests import sample_packs as sample

from .test_runs import wait_for

LISTS = cast(PackLists, SimpleNamespace(keys=sample.KEYS))


class Desk:
    def __init__(self, folder: Path, file: Path | None = None) -> None:
        self.security = FakeSecurity()
        self.server = sample.Server()
        self.loader = sample.store(folder / "packs", self.server).downloads
        self.supply = Supply(lambda: cast(Security, self.security), self.loader, LISTS, file)
        self.signed = sample.signed()

    @property
    def is_ready(self) -> bool:
        return self.supply.stock(self.signed).missing_bytes == 0


def test_an_admin_allows_the_addresses_first(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    stock = desk.supply.stock(desk.signed)
    assert stock.missing_bytes == stock.size_bytes == desk.signed.manifest.download_size
    assert stock.hosts == ("parts.example.com",)
    with pytest.raises(PackMissingError, match="no training software yet") as problem:
        desk.supply.require(desk.signed)
    assert "Allow and load" in problem.value.next_step
    assert not desk.server.requests

    desk.supply.load(desk.signed)
    wait_for(lambda: desk.is_ready, 20)
    assert [(rule.host, rule.port) for rule in desk.security.egress.rules()] == [
        ("parts.example.com", 443)
    ]
    desk.supply.require(desk.signed)
    asked = len(desk.server.requests)
    desk.supply.load(desk.signed)  # A second press loads nothing again.
    assert list(desk.supply.bring(desk.signed)) == [] and len(desk.server.requests) == asked


def test_newer_software_comes_by_itself(tmp_path: Path) -> None:
    """After an update of the app. The addresses were allowed before."""
    desk = Desk(tmp_path)
    desk.security.egress.allow("*.example.com", 443, EgressPurpose.PACK_DOWNLOAD)
    desk.supply.require(desk.signed)
    words = list(desk.supply.bring(desk.signed))
    assert words and all(it.startswith("Loading the training software") for it in words)
    assert desk.is_ready


def test_an_address_for_another_purpose_does_not_count(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.security.egress.allow("parts.example.com", 443, EgressPurpose.MODEL_DOWNLOAD)
    with pytest.raises(PackMissingError):
        desk.supply.require(desk.signed)


def test_a_company_that_works_offline(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.security.egress.offline = True
    with pytest.raises(PackError):
        desk.supply.load(desk.signed)
    assert not desk.server.requests


def test_a_try_that_failed(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.server.status = [404] * 50
    desk.supply.load(desk.signed)
    wait_for(lambda: desk.supply.stock(desk.signed).problem, 20)
    stock = desk.supply.stock(desk.signed)
    assert stock.missing_bytes and stock.next_step and stock.step is None
    with pytest.raises(ComputeError):
        list(desk.supply.bring(desk.signed))
    desk.server.status = []
    list(desk.supply.bring(desk.signed))  # The next run tries again.
    assert desk.is_ready and desk.supply.stock(desk.signed).problem is None


def _file(folder: Path, signed: SignedManifest) -> Path:
    return write_bundle(signed, sample.store(folder / "online").downloads, folder / "software")


def test_the_software_comes_from_a_file(tmp_path: Path) -> None:
    desk = Desk(tmp_path, _file(tmp_path, sample.signed()))
    assert desk.supply.stock(desk.signed).hosts == ()
    desk.supply.require(desk.signed)
    list(desk.supply.bring(desk.signed))
    assert desk.is_ready
    assert not desk.server.requests and not desk.security.egress.rules()


@pytest.mark.parametrize("wrong", ["another version", "missing", "not a pack"])
def test_a_file_that_does_not_fit(tmp_path: Path, wrong: str) -> None:
    file = tmp_path / "software"
    if wrong == "another version":
        newer = sample.manifest("2.0.0", parts=sample.manifest().parts[:1])
        _file(tmp_path, sample.signed(newer))
    elif wrong == "not a pack":
        file.write_bytes(b"something else")
    desk = Desk(tmp_path, file)
    with pytest.raises(ComputeError) as problem:
        list(desk.supply.bring(desk.signed))
    if wrong == "another version":
        assert "has version 2.0.0, and this app needs version 1.0.0" in problem.value.detail
    assert not desk.server.requests


def test_closing_ends_the_wait(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    words: Any = desk.supply.bring(desk.signed)
    desk.server.status = [503] * 1000
    next(words)
    desk.supply.close()
    assert list(words) == []

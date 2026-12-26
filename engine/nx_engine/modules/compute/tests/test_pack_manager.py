"""DSK-6: seeing, installing, repairing and removing packs. #134."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from nx_engine.contracts.compute import (
    PackError,
    PackKind,
    PackMissingError,
    PackNotTrustedError,
    PackState,
)
from nx_engine.contracts.security import AuditResult, EgressPurpose, EgressRefusedError
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.compute.packs.bundle import write_bundle
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manager import PackBusyError, Packs
from nx_engine.modules.compute.packs.manifest import Manifest, sign
from nx_engine.modules.compute.packs.store import PackStore
from nx_engine.modules.compute.probe import Probe
from nx_engine.modules.compute.settings import MemorySettings
from nx_engine.modules.compute.system import System
from nx_engine.modules.compute.tests import sample_packs as sample
from nx_engine.modules.compute.tests import sample_systems as systems

TRAINER = PackKind.TRAINER


class Setup:
    """One computer with its packs, a made-up list and made-up servers."""

    def __init__(
        self, folder: Path, system: System | None = None, *manifests: Manifest, signed: bool = True
    ) -> None:
        self.folder = folder
        self.server = sample.Server()
        self.security = FakeSecurity()
        self.security.egress.respond = self.server.handle_request
        self.users: list[str] = []
        self.clock = 0.0
        self.offer(*(manifests or (sample.manifest(gpu=sample.NVIDIA),)), signed=signed)
        system = system or systems.two_gpus()
        self.probe = Probe(MemorySettings(), folder, system=lambda: system)
        self.packs = self.start()

    def offer(self, *manifests: Manifest, signed: bool = True) -> None:
        lists = self.folder / "lists"
        lists.mkdir(parents=True, exist_ok=True)
        (lists / "keys.json").write_text(json.dumps(sample.KEYS))
        for number, manifest in enumerate(manifests):
            raw = manifest.to_bytes()
            place = lists / f"{manifest.kind.value}-{number}.json"
            place.write_bytes(raw)
            if signed:
                signature = sign(raw, sample.KEY_ID, sample.PRIVATE_KEY)
                place.with_name(place.name + ".sig").write_bytes(signature)

    def start(self) -> Packs:
        """As when the app starts."""
        lists = PackLists(self.folder / "lists")
        store = PackStore(
            self.folder / "packs",
            lambda: self.security.egress.client(EgressPurpose.PACK_DOWNLOAD),
            lists.keys,
            probe=self.probe.report,
            wait=lambda _: None,
        )
        return Packs(
            store,
            lists,
            self.probe.report,
            lambda: self.security,
            used_by=lambda kind, version: self.users,
            clock=lambda: self.clock,
        )


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_install_runs_in_the_background_and_ends_ready(setup: Setup) -> None:
    before = setup.packs.status(TRAINER)
    assert before.state is PackState.NOT_INSTALLED
    assert before.newest_version == "1.0.0"
    assert before.hosts == ("parts.example.com",)
    assert before.download_bytes == len(sample.PYTHON) + len(sample.WHEEL)
    setup.packs.install(TRAINER)
    after = setup.packs.wait(TRAINER, 30)
    assert after.state is PackState.READY
    assert after.installed_versions == ("1.0.0",)
    assert after.download_bytes is None
    assert setup.packs.require(TRAINER).programs["python"].is_file()
    log = [(entry.action, entry.result) for entry in setup.security.audit.entries]
    assert ("compute.pack_installed", AuditResult.STARTED) in log
    assert log[-1] == ("compute.pack_installed", AuditResult.SUCCEEDED)


def test_progress_is_shown_and_a_second_start_is_refused(setup: Setup) -> None:
    reached, go_on = threading.Event(), threading.Event()
    answer = setup.server.handle_request

    def slow(request: httpx.Request) -> httpx.Response:
        reached.set()
        go_on.wait(30)
        return answer(request)

    setup.security.egress.respond = slow
    setup.packs.install(TRAINER)
    assert reached.wait(30)
    status = setup.packs.status(TRAINER)
    assert status.state is PackState.INSTALLING
    assert status.progress is not None
    assert status.job_id
    with pytest.raises(PackBusyError):
        setup.packs.install(TRAINER)
    with pytest.raises(PackBusyError):
        setup.packs.remove(TRAINER, "1.0.0")
    with pytest.raises(PackMissingError, match="being installed"):
        setup.packs.require(TRAINER)
    go_on.set()
    assert setup.packs.wait(TRAINER, 30).state is PackState.READY


def test_cancel_keeps_what_was_loaded(setup: Setup) -> None:
    answer = setup.server.handle_request

    def cancel_at_the_second(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".whl"):
            setup.packs.cancel(TRAINER)
        return answer(request)

    setup.security.egress.respond = cancel_at_the_second
    setup.packs.install(TRAINER)
    status = setup.packs.wait(TRAINER, 30)
    assert status.state is PackState.NOT_INSTALLED
    assert status.reason == "The installation was cancelled."
    assert status.download_bytes is not None
    assert status.download_bytes <= len(sample.WHEEL), "the first part is not loaded again"
    assert setup.security.audit.entries[-1].result is AuditResult.CANCELLED


def test_a_failed_download_says_why_and_goes_on_next_time(setup: Setup) -> None:
    setup.server.content.pop("sample_lib-1.0-py3-none-any.whl")
    setup.packs.install(TRAINER)
    status = setup.packs.wait(TRAINER, 30)
    assert status.state is PackState.NOT_INSTALLED
    assert status.reason
    assert status.next_step
    setup.server.content = dict(sample.CONTENT)
    setup.packs.install(TRAINER)
    assert setup.packs.wait(TRAINER, 30).state is PackState.READY


def test_a_deleted_file_shows_as_damaged_and_repair_brings_it_back(setup: Setup) -> None:
    setup.packs.install(TRAINER)
    setup.packs.wait(TRAINER, 30)
    lost = setup.packs.require(TRAINER).root / sample.SITE / "sample_lib" / "large.bin"
    lost.unlink()
    setup.clock += 60
    status = setup.packs.status(TRAINER)
    assert status.state is PackState.DAMAGED
    assert status.reason is not None and "1 files of version 1.0.0" in status.reason
    setup.packs.repair(TRAINER, "1.0.0")
    assert setup.packs.wait(TRAINER, 30).state is PackState.READY
    assert lost.is_file()


def test_two_versions_side_by_side_and_a_used_one_stays(setup: Setup) -> None:
    setup.packs.install(TRAINER)
    setup.packs.wait(TRAINER, 30)
    setup.offer(sample.manifest("1.1.0", gpu=sample.NVIDIA))
    packs = setup.start()
    status = packs.status(TRAINER)
    assert (status.installed_versions, status.newest_version) == (("1.0.0",), "1.1.0")
    packs.install(TRAINER)
    assert packs.wait(TRAINER, 30).installed_versions == ("1.0.0", "1.1.0")
    assert packs.require(TRAINER, "1.0.0").version == "1.0.0"
    assert packs.require(TRAINER).version == "1.1.0"

    setup.users = ["Claims triage, first try"]
    with pytest.raises(PackError, match="Claims triage, first try"):
        packs.remove(TRAINER, "1.0.0")
    setup.users = []
    assert packs.remove(TRAINER, "1.0.0").installed_versions == ("1.1.0",)
    packs.remove(TRAINER, "1.1.0")
    assert not any((setup.folder / "packs").iterdir()), "no file is left"


def test_a_driver_that_is_too_old_is_found_before_the_download(tmp_path: Path) -> None:
    setup = Setup(tmp_path, systems.driver_old())
    status = setup.packs.status(TRAINER)
    assert status.state is PackState.NOT_INSTALLED
    assert status.reason is not None and "driver 580 or later" in status.reason
    with pytest.raises(PackError, match="driver 580 or later"):
        setup.packs.install(TRAINER)
    assert setup.server.requests == []


def test_the_reason_when_there_is_no_pack_for_this_computer(tmp_path: Path) -> None:
    setup = Setup(tmp_path, systems.mac())
    for kind in PackKind:
        status = setup.packs.status(kind)
        assert status.state is PackState.NOT_AVAILABLE
        assert status.reason and status.next_step
        with pytest.raises(PackError):
            setup.packs.install(kind)


def test_a_pack_for_the_gpu_wins_over_one_for_any_computer(tmp_path: Path) -> None:
    both = (sample.manifest("1-cpu"), sample.manifest("1-gpu", gpu=sample.NVIDIA))
    assert Setup(tmp_path / "a", None, *both).packs.status(TRAINER).newest_version == "1-gpu"
    amd = Setup(tmp_path / "b", systems.linux_amd(), *both)
    assert amd.packs.status(TRAINER).newest_version == "1-cpu"


def test_a_list_without_a_good_signature_is_not_offered(tmp_path: Path) -> None:
    setup = Setup(tmp_path, signed=False)
    assert setup.packs.status(TRAINER).state is PackState.NOT_AVAILABLE


def test_a_developer_key_is_made_on_the_computer_and_works_only_there(tmp_path: Path) -> None:
    setup = Setup(tmp_path, signed=False)
    mine = PackLists(tmp_path / "lists", development_key=tmp_path / "one" / "development.key")
    again = PackLists(tmp_path / "lists", development_key=tmp_path / "one" / "development.key")
    other = PackLists(tmp_path / "lists", development_key=tmp_path / "two" / "development.key")
    assert len(mine.all()) == 1
    assert mine.keys == again.keys != other.keys
    assert setup.packs.status(TRAINER).state is PackState.NOT_AVAILABLE, "a release has no such key"


# --- install from a file ---------------------------------------------------


@pytest.fixture
def bundle(tmp_path: Path) -> Iterator[Path]:
    """Made on another computer, with internet."""
    there = sample.store(tmp_path / "other computer")
    yield write_bundle(sample.signed(), there.downloads, tmp_path / "Schulung ä.nxpack")


def test_install_from_a_file_opens_no_connection(setup: Setup, bundle: Path) -> None:
    setup.security.egress.offline = True
    setup.packs.install(TRAINER, from_file=bundle)
    assert setup.packs.wait(TRAINER, 30).state is PackState.READY
    assert setup.server.requests == []


def test_another_pack_that_ends_first_does_not_take_the_parts_away(
    setup: Setup, bundle: Path
) -> None:
    """Packs share parts such as Python. Each installation deletes its downloads at its end."""
    setup.security.egress.offline = True
    store = setup.packs.store
    with store.alone():  # the other installation is at work
        setup.packs.install(TRAINER, from_file=bundle)
        time.sleep(0.3)
        store.downloads.forget(sample.signed().manifest.parts)
    status = setup.packs.wait(TRAINER, 30)
    assert status.state is PackState.READY, status.reason


def test_a_wrong_file_is_refused_with_a_reason(setup: Setup, bundle: Path, tmp_path: Path) -> None:
    with pytest.raises(PackError, match="cannot be found"):
        setup.packs.install(TRAINER, from_file=tmp_path / "missing.nxpack")
    setup.packs.install(PackKind.DOCUMENTS, from_file=bundle)
    status = setup.packs.wait(PackKind.DOCUMENTS, 30)
    assert status.reason == "This file holds the pack “Training on NVIDIA GPUs”."
    noise = tmp_path / "noise.nxpack"
    noise.write_bytes(b"not a pack")
    setup.packs.install(TRAINER, from_file=noise)
    assert setup.packs.wait(TRAINER, 30).reason == "This file is not a complete add-on pack."


def test_a_pack_can_be_saved_for_a_computer_without_internet(setup: Setup, tmp_path: Path) -> None:
    file = tmp_path / "USB" / "training.nxpack"
    with pytest.raises(PackError, match="folder “USB” cannot be found"):
        setup.packs.save(TRAINER, file)
    file.parent.mkdir()
    setup.packs.save(TRAINER, file)
    assert setup.packs.wait(TRAINER, 30).state is PackState.NOT_INSTALLED
    assert setup.security.audit.actions()[-1] == "compute.pack_saved"
    other = Setup(tmp_path / "other")
    other.security.egress.offline = True
    other.packs.install(TRAINER, from_file=file)
    assert other.packs.wait(TRAINER, 30).state is PackState.READY


def test_an_installed_pack_whose_signature_we_do_not_know(setup: Setup) -> None:
    setup.packs.install(TRAINER)
    assert setup.packs.wait(TRAINER, 30).state is PackState.READY
    (setup.packs.store.root(TRAINER, "1.0.0") / "pack.sig").write_text("{}")
    setup.clock += 3600
    assert setup.packs.status(TRAINER).state is PackState.DAMAGED
    with pytest.raises(PackNotTrustedError):
        setup.packs.require(TRAINER)


def test_a_licence_that_is_not_open_source_comes_first(tmp_path: Path) -> None:
    parts = (
        sample.part("python.tar.gz", sample.PYTHON, format="tar", licence="PSF-2.0"),
        sample.part("sample.whl", sample.WHEEL, licence="LicenseRef-NVIDIA-Proprietary"),
    )
    setup = Setup(tmp_path, None, sample.manifest(parts=parts))
    assert setup.packs.status(TRAINER).licences == ("LicenseRef-NVIDIA-Proprietary", "PSF-2.0")


# --- security --------------------------------------------------------------


def test_offline_mode_is_named_and_not_overruled(setup: Setup) -> None:
    setup.security.egress.offline = True
    with pytest.raises(EgressRefusedError):
        setup.packs.install(TRAINER)
    assert setup.packs.status(TRAINER).state is PackState.NOT_INSTALLED


def test_a_publisher_that_sends_a_download_to_one_of_many_servers(tmp_path: Path) -> None:
    """Hugging Face does that. Which one it is depends on the place of the user."""
    parts = (
        sample.part("python.tar.gz", sample.PYTHON, format="tar", passes_on_to=("*.hf.example",)),
    )
    setup = Setup(tmp_path, None, sample.manifest(parts=parts))
    assert setup.packs.status(TRAINER).hosts == ("*.hf.example", "parts.example.com")
    setup.packs.install(TRAINER)
    assert setup.packs.wait(TRAINER, 30).state is PackState.READY
    setup.security.egress.check("https://eu.hf.example/", EgressPurpose.PACK_DOWNLOAD)
    with pytest.raises(EgressRefusedError):
        setup.security.egress.check("https://hf.example.org/", EgressPurpose.PACK_DOWNLOAD)


def test_nothing_is_changed_when_the_log_cannot_be_written(setup: Setup) -> None:
    setup.security.audit.available = False
    with pytest.raises(Exception, match="activity log"):
        setup.packs.install(TRAINER)
    assert setup.packs.status(TRAINER).state is PackState.NOT_INSTALLED
    assert setup.server.requests == []

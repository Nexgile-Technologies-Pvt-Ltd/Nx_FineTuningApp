"""DSK-6: add-on packs from a verified package. #134, all pack corner cases."""

from __future__ import annotations

import errno
import io
import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest
from nx_engine.contracts.compute import (
    PackError,
    PackKind,
    PackMissingError,
    PackNotTrustedError,
)
from nx_engine.modules.compute.packs import archives, download
from nx_engine.modules.compute.packs.bundle import read_bundle, write_bundle
from nx_engine.modules.compute.packs.manifest import open_manifest, sign
from nx_engine.modules.compute.packs.progress import CancelledError, Work
from nx_engine.modules.compute.probe import Probe
from nx_engine.modules.compute.settings import MemorySettings
from nx_engine.modules.compute.tests import sample_packs as sample
from nx_engine.modules.compute.tests import sample_systems as systems

TRAINER = PackKind.TRAINER


def files_below(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


# --- acceptance criteria ---------------------------------------------------


def test_a_pack_is_installed_and_its_programs_are_found(tmp_path: Path) -> None:
    store = sample.store(tmp_path / "Pakete für Jürgen")
    with pytest.raises(PackMissingError):
        store.require(TRAINER)
    steps: list[tuple[str, int, int]] = []
    pack = store.install(sample.signed(), Work(report=lambda *s: steps.append(s)))
    assert pack.version == "1.0.0"
    assert pack.programs["python"].read_bytes() == b"#!sample python"
    assert os.access(pack.programs["python"], os.X_OK)
    found = files_below(pack.root)
    assert f"{sample.SITE}/sample_lib/large.bin" in found
    assert f"{sample.SITE}/extra/__init__.py" in found
    assert "python/share/data.txt" in found
    assert "python/share/notes.txt" not in found, "`only` leaves it out"
    assert "python/bin/python" in found, "a link becomes a copy"
    assert not any("__pycache__" in path for path in found), "Python would change these files"
    assert not any("_dbm" in path for path in found), "it holds Berkeley DB (#189)"
    assert not (tmp_path / "Pakete für Jürgen" / "downloads").exists() or not files_below(
        store.downloads.folder
    )
    assert {s[0] for s in steps} == {"Downloading", "Unpacking"}
    assert all(done <= total for _, done, total in steps)


def test_a_changed_byte_in_a_part_is_refused(tmp_path: Path) -> None:
    changed = bytearray(sample.WHEEL)
    changed[len(changed) // 2] ^= 1
    server = sample.Server(sample.CONTENT | {"sample_lib-1.0-py3-none-any.whl": bytes(changed)})
    store = sample.store(tmp_path, server)
    with pytest.raises(PackNotTrustedError, match="not the file that the list names"):
        store.install(sample.signed())
    assert store.versions(TRAINER) == []
    # The good part is kept, the bad one is deleted.
    assert len(files_below(store.downloads.folder)) == 1


def test_a_changed_list_or_signature_is_refused() -> None:
    raw = sample.manifest().to_bytes()
    signature = sign(raw, sample.KEY_ID, sample.PRIVATE_KEY)
    for place in range(0, len(raw), 97):
        changed = bytearray(raw)
        changed[place] ^= 1
        with pytest.raises(PackNotTrustedError, match="signature of this pack is wrong"):
            open_manifest(bytes(changed), signature, sample.KEYS)
    with pytest.raises(PackNotTrustedError, match="does not know"):
        open_manifest(raw, sign(raw, "other-key", sample.PRIVATE_KEY), sample.KEYS)
    for broken in (b"", b"{}", b"no json", b'{"key": "sample-key", "ed25519": "??"}'):
        with pytest.raises(PackNotTrustedError):
            open_manifest(raw, broken, sample.KEYS)


def test_nothing_outside_the_folder_is_touched(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "keep.txt").write_text("mine")
    store = sample.store(tmp_path / "packs")
    store.install(sample.signed())
    assert files_below(home) == {"keep.txt"}
    assert {p.name for p in tmp_path.iterdir()} == {"home", "packs"}


@pytest.mark.parametrize(
    "name", ["../outside.txt", "/outside.txt", "a/../../outside.txt", "C:/outside.txt", "..\\out"]
)
def test_an_archive_cannot_write_outside(tmp_path: Path, name: str) -> None:
    content = sample.zipped({name: b"bad"})
    chosen = sample.manifest(
        parts=(sample.part("evil.zip", content, format="zip"),), programs={"python": "a"}
    )
    store = sample.store(tmp_path / "packs", sample.Server({"evil.zip": content}))
    with pytest.raises(PackError, match="outside its folder"):
        store.install(sample.signed(chosen))
    assert not any("out" in f for f in files_below(tmp_path))


def test_after_removal_no_file_is_left(tmp_path: Path) -> None:
    store = sample.store(tmp_path)
    pack = store.install(sample.signed())
    cache = pack.root / sample.SITE / "sample_lib" / "__pycache__"
    cache.mkdir()
    (cache / "made_later.pyc").write_bytes(b"x")
    os.chmod(pack.programs["python"], 0o444)
    with pytest.raises(PackError, match="in use by run 7"):
        store.remove(TRAINER, "1.0.0", in_use=["run 7"])
    store.remove(TRAINER, "1.0.0")
    assert list(tmp_path.iterdir()) == []


# --- corner cases ----------------------------------------------------------


def test_a_broken_download_goes_on_where_it_stopped(tmp_path: Path) -> None:
    server = sample.Server()
    store = sample.store(tmp_path, server)
    # The archive packs well, so use a part that is large on the line too.
    big = os.urandom(900_000)
    server.content["big.bin"] = big
    chosen = sample.manifest(
        parts=(*sample.manifest().parts, sample.part("big.bin", big, format="file", to="data"))
    )
    server.break_after = [10**9, 10**9, 200_000, 100_000]
    store.install(sample.signed(chosen))
    ranges = [wanted for name, wanted in server.requests if name == "big.bin"]
    assert ranges[0] is None
    assert len(ranges) == 3
    assert all(r and int(r[6:-1]) > 0 for r in ranges[1:])
    sent_twice = server.sent - sum(p.size for p in chosen.parts)
    assert sent_twice == 0


def test_a_server_that_only_sends_whole_files(tmp_path: Path) -> None:
    big = os.urandom(300_000)
    server = sample.Server(sample.CONTENT | {"big.bin": big})
    server.knows_ranges = False
    server.break_after = [10**9, 10**9, 100_000]
    chosen = sample.manifest(
        parts=(*sample.manifest().parts, sample.part("big.bin", big, format="file", to="data"))
    )
    pack = sample.store(tmp_path, server).install(sample.signed(chosen))
    assert (pack.root / "data" / "big.bin").read_bytes() == big


def test_a_line_that_stays_down_ends_with_a_reason(tmp_path: Path) -> None:
    server = sample.Server()
    server.status = [503] * download.TRIES
    store = sample.store(tmp_path, server)
    with pytest.raises(PackError, match="the server answered 503") as stopped:
        store.install(sample.signed())
    assert "goes on where it stopped" in stopped.value.next_step
    store.install(sample.signed())  # The next try works.

    gone = sample.store(tmp_path / "two", sample.Server({}))
    with pytest.raises(PackError, match="not at its address"):
        gone.install(sample.signed())


def test_too_little_space_is_found_before_the_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = sample.Server()
    store = sample.store(tmp_path, server)
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage._replace(free=1_000_000))
    with pytest.raises(PackError, match="not enough space") as refused:
        store.install(sample.signed())
    assert refused.value.next_step.startswith("Free at least")
    assert server.requests == []


def test_a_disk_that_fills_up_leaves_a_clean_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = sample.store(tmp_path)
    real = shutil.copyfileobj

    def full(source: io.BufferedReader, target: io.BufferedWriter, size: int = 0) -> None:
        if target.name.endswith("large.bin"):
            raise OSError(errno.ENOSPC, "No space left on device")
        real(source, target, size)

    with monkeypatch.context() as patched:
        patched.setattr(archives, "copyfileobj", full)
        with pytest.raises(PackError, match="The disk is full"):
            store.install(sample.signed())
    assert store.versions(TRAINER) == []
    assert all(name.startswith("downloads/") for name in files_below(tmp_path))
    # What was loaded is kept, so the next try needs no network.
    offline = sample.store(tmp_path, sample.Server({}))
    assert offline.install(sample.signed()).version == "1.0.0"


def test_an_old_driver_is_found_before_the_download(tmp_path: Path) -> None:
    def probe(system: object) -> Probe:
        return Probe(MemorySettings(), tmp_path, system=system)  # type: ignore[arg-type]

    chosen = sample.signed(sample.manifest(gpu=sample.NVIDIA))
    server = sample.Server()
    for system, message in (
        (systems.driver_old, "It is version 470.82.01"),
        (systems.linux_amd, "needs a GPU from NVIDIA"),
        (systems.windows_nvidia, "is for linux"),
    ):
        store = sample.store(tmp_path, server, probe=probe(system).report)
        with pytest.raises(PackError, match=message):
            store.install(chosen)
    assert server.requests == []
    store = sample.store(tmp_path, server, probe=probe(systems.linux_nvidia).report)
    assert store.install(chosen).version == "1.0.0"


def test_two_versions_can_exist(tmp_path: Path) -> None:
    store = sample.store(tmp_path)
    store.install(sample.signed(sample.manifest("2026.12.9")))
    store.install(sample.signed(sample.manifest("2026.12.10")))
    assert store.versions(TRAINER) == ["2026.12.9", "2026.12.10"]
    assert store.require(TRAINER).version == "2026.12.10"
    assert store.require(TRAINER, "2026.12.9").version == "2026.12.9"
    store.remove(TRAINER, "2026.12.10")
    assert store.require(TRAINER).version == "2026.12.9"


def test_repair_brings_back_deleted_and_changed_files(tmp_path: Path) -> None:
    server = sample.Server()
    store = sample.store(tmp_path, server)
    pack = store.install(sample.signed())
    library = pack.root / sample.SITE / "sample_lib"
    (library / "large.bin").unlink()
    (library / "__init__.py").write_bytes(b"NAME = 'simple'\n")  # The same length.
    with pytest.raises(PackError, match="2 files of the add-on pack") as damaged:
        store.require(TRAINER)
    assert "Repair" in damaged.value.next_step

    server.requests.clear()
    store.repair(TRAINER, "1.0.0")
    assert [name for name, _ in server.requests] == ["sample_lib-1.0-py3-none-any.whl"]
    assert (library / "__init__.py").read_bytes() == b"NAME = 'sample'\n"
    assert store.damaged_files(TRAINER, "1.0.0", thorough=True) == []
    # Nothing to do: no connection at all.
    server.requests.clear()
    store.repair(TRAINER, "1.0.0")
    assert server.requests == []


def test_a_file_that_was_only_touched_is_not_damaged(tmp_path: Path) -> None:
    store = sample.store(tmp_path)
    pack = store.install(sample.signed())
    os.utime(pack.programs["python"], (1, 1))
    assert store.require(TRAINER).version == "1.0.0"


def test_a_changed_list_in_the_folder_is_noticed(tmp_path: Path) -> None:
    store = sample.store(tmp_path)
    pack = store.install(sample.signed())
    path = pack.root / "pack.json"
    path.write_bytes(path.read_bytes().replace(b"python3.12", b"python3.99"))
    with pytest.raises(PackNotTrustedError):
        store.require(TRAINER)
    store.remove(TRAINER, "1.0.0")
    assert store.versions(TRAINER) == []


def test_cancel_keeps_what_was_loaded(tmp_path: Path) -> None:
    server = sample.Server()
    calls = iter([False, False, False, True])
    store = sample.store(tmp_path, server)
    with pytest.raises(CancelledError):
        store.install(sample.signed(), Work(is_cancelled=lambda: next(calls, True)))
    assert store.versions(TRAINER) == []
    store.install(sample.signed())


def test_what_an_interrupted_step_left_is_removed(tmp_path: Path) -> None:
    left = tmp_path / "trainer" / "1.0.0.new" / "python"
    left.mkdir(parents=True)
    (left / "half").write_bytes(b"x")
    store = sample.store(tmp_path)
    assert store.versions(TRAINER) == []
    store.clean_up()
    assert not (tmp_path / "trainer").exists()


def test_a_pack_from_a_file_needs_no_network(tmp_path: Path) -> None:
    online = sample.store(tmp_path / "online")
    file = write_bundle(sample.signed(), online.downloads, tmp_path / "trainer.nxpack")

    server = sample.Server({})
    offline = sample.store(tmp_path / "offline", server)
    chosen = read_bundle(file, offline.downloads, sample.KEYS)
    assert offline.install(chosen).version == "1.0.0"
    assert server.requests == []


def test_a_changed_or_wrong_file_is_refused(tmp_path: Path) -> None:
    online = sample.store(tmp_path / "online")
    file = write_bundle(sample.signed(), online.downloads, tmp_path / "trainer.nxpack")
    part = sample.manifest().parts[1]
    with zipfile.ZipFile(file) as archive:
        content = {name: archive.read(name) for name in archive.namelist()}
    offline = sample.store(tmp_path / "offline")

    def attempt(changes: dict[str, bytes]) -> None:
        other = tmp_path / "other.nxpack"
        other.write_bytes(sample.zipped({k: v for k, v in (content | changes).items() if v}))
        with pytest.raises(PackNotTrustedError):
            read_bundle(other, offline.downloads, sample.KEYS)

    attempt({f"parts/{part.sha256}": sample.WHEEL[:-1] + b"?"})
    attempt({f"parts/{part.sha256}": sample.WHEEL + b"?"})
    attempt({f"parts/{part.sha256}": b""})
    attempt({"pack.json": content["pack.json"].replace(b"Sample", b"Simple")})
    (tmp_path / "no.nxpack").write_bytes(b"not a zip")
    with pytest.raises(PackNotTrustedError, match="not a complete add-on pack"):
        read_bundle(tmp_path / "no.nxpack", offline.downloads, sample.KEYS)


def test_the_list_refuses_what_it_does_not_know() -> None:
    data = json.loads(sample.manifest().to_bytes())
    for changes in (
        {"surprise": 1},
        {"version": "../1"},
        {"programs": {"python": "../../bin/sh"}},
        {"parts": [data["parts"][0] | {"url": "http://parts.example.com/x"}]},
        {"parts": [data["parts"][0], data["parts"][0]]},
    ):
        raw = json.dumps(data | changes).encode()
        with pytest.raises(PackNotTrustedError, match="cannot read the list"):
            open_manifest(raw, sign(raw, sample.KEY_ID, sample.PRIVATE_KEY), sample.KEYS)

"""Files from outside: what they are, and what an antivirus program says (NFR-10)."""

from __future__ import annotations

import ctypes
import os
import pickle
import shutil
import sys
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.security import (
    AuditFilter,
    AuditResult,
    MalwareFoundError,
    ScanFailedError,
    UnsafeFileError,
)
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.security.scanner import antivirus, content
from nx_engine.modules.security.scanner.antivirus import Amsi, ClamAv, Defender
from nx_engine.modules.security.scanner.service import FileScanner
from nx_engine.modules.security.tests.contract_suite import FileScannerSuite, safetensors

# The harmless file with which every maker lets people try an antivirus program. In two parts, so
# that no program stops at this source: https://www.eicar.org/download-anti-malware-testfile/
EICAR = "X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


class Program:
    """An antivirus program that a test controls."""

    name = "Test program"

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.seen: list[Path] = []

    def scan(self, files: Sequence[Path]) -> None:
        self.seen += files
        if self.error:
            raise self.error


def write(folder: Path, name: str, data: bytes) -> dict[str, Path]:
    path = folder / "file"
    path.write_bytes(data)
    return {name: path}


class TestTheRealScanner(FileScannerSuite):
    @pytest.fixture
    def scanner(self) -> FileScanner:
        return FileScanner(FakeAudit(), lambda: None)


# What a file is


@pytest.mark.parametrize(
    ("name", "data", "reason"),
    [
        ("model.safetensors", b"", "cut off"),
        ("model.safetensors", safetensors()[:-1], "does not fit its content"),
        ("model.safetensors", safetensors() + b"\x7fELF", "does not fit its content"),
        ("model.safetensors", safetensors(data_offsets=[4, 16]), "belong to no tensor"),
        ("model.safetensors", safetensors(data_offsets=["a", 16]), "cannot be read"),
        ("model.safetensors", safetensors(data_offsets=[]), "cannot be read"),
        ("model.safetensors", (2).to_bytes(8, "little") + b"{}", "does not fit its content"),
        ("model.safetensors", pickle.dumps({"weight": [1.0]}), "not a safetensors file"),
        ("config.json", b"{", "not valid JSON"),
        ("config.json", b"[" * 100_000, "not valid JSON"),
        ("README.md", b"MZ\x90\x00 This program cannot", "a program for Windows"),
        ("README.md", b"\x7fELF\x02\x01", "a program for Linux"),
        ("notes.txt", b"text and \x00 then more", "not a text"),
        ("notes.txt", b"\xff\xfe\x00", "not a text"),
        ("notes.txt", "é".encode()[:1], "not a text"),
        ("tokenizer.model", b"other", "not a tokenizer"),
        ("model.gguf", b"GGUF\x03\x00\x00\x00", "makes those itself"),
        ("adapter_model.bin", pickle.dumps([1]), "can run code"),
        ("modeling_custom.py", b"print()", "not a kind of file"),
        ("weights.npz", b"other", "not a kind of file"),
    ],
)
def test_what_could_run_or_hide_something_is_refused(
    tmp_path: Path, name: str, data: bytes, reason: str
) -> None:
    [path] = write(tmp_path, name, data).values()
    with pytest.raises(UnsafeFileError, match=reason):
        content.look_at(name, path)


def test_weights_saved_with_pickle_are_refused_under_any_name(tmp_path: Path) -> None:
    path = tmp_path / "weights"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("archive/data.pkl", pickle.dumps([1]))
    for name in ("pytorch_model.bin", "model.safetensors", "config.json", "README.md"):
        with pytest.raises(UnsafeFileError):
            content.look_at(name, path)


def test_a_header_length_that_looks_like_a_program_is_fine(tmp_path: Path) -> None:
    """The first two bytes of a safetensors file are a length, and may spell “MZ”."""
    numbers = safetensors()
    length = int.from_bytes(b"MZ", "little")
    header = numbers[8:-16].ljust(length)
    path = tmp_path / "model.safetensors"
    path.write_bytes(length.to_bytes(8, "little") + header + bytes(16))
    assert path.read_bytes().startswith(b"MZ")
    content.look_at("model.safetensors", path)


def test_a_huge_text_is_refused_before_it_is_read(tmp_path: Path) -> None:
    path = tmp_path / "file"
    with path.open("wb") as file:
        file.truncate(content.MAX_TEXT + 1)
    for name in ("config.json", "README.md", "tokenizer.model"):
        with pytest.raises(UnsafeFileError, match="far too large"):
            content.look_at(name, path)


# The antivirus program


def test_the_program_sees_everything_but_large_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(content, "MAX_TEXT", 100)
    program = Program()
    (tmp_path / "small").write_bytes(b"{}")
    (tmp_path / "large").write_bytes(safetensors(bytes(4000)))
    files = {"config.json": tmp_path / "small", "model.safetensors": tmp_path / "large"}
    report = FileScanner(FakeAudit(), lambda: program).check(files)
    assert program.seen == [tmp_path / "small"]
    assert (report.files, report.antivirus) == (2, "Test program")


def test_a_computer_without_a_program_is_told_so(tmp_path: Path) -> None:
    report = FileScanner(FakeAudit(), lambda: None).check(write(tmp_path, "config.json", b"{}"))
    assert report.antivirus is None


@pytest.mark.parametrize(
    "error",
    [ScanFailedError("It stopped."), MalwareFoundError("config.json", "Bad.One", "Test program")],
)
def test_a_program_that_fails_or_finds_something_keeps_the_file_out(
    tmp_path: Path, error: UnsafeFileError
) -> None:
    audit = FakeAudit()
    with pytest.raises(type(error)):
        FileScanner(audit, lambda: Program(error)).check(write(tmp_path, "config.json", b"{}"))
    [entry] = audit.search(AuditFilter()).entries
    assert (entry.action, entry.result) == ("security.file_refused", AuditResult.REFUSED)
    assert entry.details == {"reason": error.code}


@pytest.fixture
def clamscan(tmp_path: Path) -> Callable[[str], ClamAv]:
    """A `clamscan` that prints what a test wants."""

    def make(script: str) -> ClamAv:
        program = tmp_path / "clamscan"
        program.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        program.chmod(0o755)
        return ClamAv(str(program))

    return make


needs_shell = pytest.mark.skipif(sys.platform == "win32", reason="ClamAV is asked on Linux only")


@needs_shell
@pytest.mark.parametrize(
    ("script", "error", "reason"),
    [
        ("echo '/a/b: c.txt: Win.Test-1 FOUND'; exit 1", MalwareFoundError, "Win.Test-1"),
        (
            "echo '/a/x.txt: Heuristics.Limits.Exceeded.MaxFileSize FOUND'; exit 2",
            ScanFailedError,
            "all of x.txt",
        ),
        ("echo 'ERROR: database is too old'; exit 2", ScanFailedError, "too old"),
        ("exit 2", ScanFailedError, "code 2"),
    ],
)
def test_every_answer_but_a_clean_one_stops(
    tmp_path: Path,
    clamscan: Callable[[str], ClamAv],
    script: str,
    error: type[Exception],
    reason: str,
) -> None:
    file = tmp_path / "file.txt"
    file.write_text("x")
    with pytest.raises(error, match=reason):
        clamscan(script).scan([file])


@needs_shell
def test_a_program_that_hangs_or_is_gone(
    tmp_path: Path, clamscan: Callable[[str], ClamAv], monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "file.txt"
    file.write_text("x")
    monkeypatch.setattr(antivirus, "TIMEOUT_SECONDS", 0.2)
    with pytest.raises(ScanFailedError, match="did not finish"):
        clamscan("exec sleep 5").scan([file])
    with pytest.raises(ScanFailedError, match="could not be started"):
        ClamAv(str(tmp_path / "missing")).scan([file])


def test_a_file_that_clamav_would_skip_is_not_called_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(antivirus, "LIMIT", 10)
    file = tmp_path / "large.bin"
    file.write_bytes(bytes(11))
    with pytest.raises(ScanFailedError, match="as large as large"):
        ClamAv("clamscan").scan([file])


def test_the_real_clamav(tmp_path: Path) -> None:
    """Set NX_CLAMAV_DATABASE to a folder that `freshclam` has filled."""
    database = os.environ.get("NX_CLAMAV_DATABASE")
    program = shutil.which("clamscan")
    if not program or not database:
        pytest.skip("not run: needs ClamAV and NX_CLAMAV_DATABASE")
    scanner = ClamAv(program, Path(database))
    good, bad = tmp_path / "good — ü.txt", tmp_path / "bad.txt"
    good.write_text("Hello")
    bad.write_text(EICAR)
    scanner.scan([good])
    with pytest.raises(MalwareFoundError, match=r"ClamAV found malware in “bad\.txt”: Eicar"):
        scanner.scan([good, bad])


class Library:
    """Plays amsi.dll."""

    def __init__(self, code: int = 0, result: int = 0) -> None:
        self.code = code
        self.result = result

    def AmsiScanBuffer(self, *arguments: Any) -> int:
        arguments[-1]._obj.value = self.result
        return self.code


@pytest.mark.parametrize(
    ("library", "error"),
    [
        (Library(result=32768), MalwareFoundError),
        (Library(result=16384), MalwareFoundError),
        (Library(code=0x80070015), ScanFailedError),
        (Library(code=0x80004005), ScanFailedError),
    ],
    ids=["malware", "blocked by an admin", "switched off meanwhile", "an error"],
)
def test_the_answers_of_windows(tmp_path: Path, library: Library, error: type[Exception]) -> None:
    file = tmp_path / "file.txt"
    file.write_text("x")
    with pytest.raises(error):
        Amsi(library, ctypes.c_void_p()).scan([file])
    Amsi(Library(result=1), ctypes.c_void_p()).scan([file])


@pytest.mark.skipif(sys.platform != "win32", reason="not run: needs Windows")
def test_the_real_program_of_windows(tmp_path: Path) -> None:
    scanner = Amsi.connect()
    if scanner is None:
        pytest.skip("not run: no antivirus program is registered on this computer")
    assert (scanner._ask("test", EICAR.encode()) or 0) >= 32768
    assert (scanner._ask("test", b"Hello") or 0) < 16384


def test_defender_is_found_in_its_newest_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    assert Defender.find() is None
    platform = tmp_path / "Microsoft/Windows Defender/Platform"
    for version in ("4.18.26010.1-0", "4.18.26110.3-0"):
        (platform / version).mkdir(parents=True)
        (platform / version / "MpCmdRun.exe").touch()
    found = Defender.find()
    assert found is not None and "26110" in found._program

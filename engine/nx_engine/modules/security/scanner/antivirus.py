"""The antivirus program of this computer. The app brings none of its own.

- Linux: ClamAV, when it is installed. It is a program of its own under GPL-2.0, which we start and
  do not ship: https://docs.clamav.net/manual/Usage/Scanning.html
- Windows: any program that registered with AMSI, so also those of other makers than Microsoft:
  https://learn.microsoft.com/windows/win32/api/amsi/nf-amsi-amsiscanbuffer
- macOS: has no way to ask its own scanner about a file. It checks programs when they start.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from nx_engine.contracts.security import MalwareFoundError, ScanFailedError

LIMIT = 2_000_000_000
"""The largest file that ClamAV reads."""
TIMEOUT_SECONDS = 30 * 60
OLDEST_DAYS = 14
"""(proposed) With older data an antivirus program would miss what is new."""


class Antivirus(Protocol):
    @property
    def name(self) -> str: ...

    def scan(self, files: Sequence[Path]) -> None:
        """Raises MalwareFoundError, or ScanFailedError when it could not look at every file."""
        ...


def find() -> Antivirus | None:
    """The program of this computer, or None when there is none that the app can ask."""
    if sys.platform == "win32":
        return Amsi.connect()
    if sys.platform == "linux":
        return ClamAv.find()
    return None


class ClamAv:
    name = "ClamAV"

    def __init__(self, program: str, database: Path | None = None) -> None:
        self._program = program
        self._database = database

    @classmethod
    def find(cls, database: Path | None = None) -> ClamAv | None:
        program = shutil.which("clamscan")
        return cls(program, database) if program else None

    def scan(self, files: Sequence[Path]) -> None:
        if too_large := [file.name for file in files if file.stat().st_size > LIMIT]:
            raise ScanFailedError(f"ClamAV cannot read files as large as {', '.join(too_large)}.")
        with tempfile.TemporaryDirectory() as folder:
            listed = Path(folder) / "files.txt"
            names = [str(file.absolute()) for file in files]
            if wrong := [name for name in names if "\n" in name]:
                raise ScanFailedError(f"The name {wrong[0]!r} has a line break.")
            listed.write_bytes(b"".join(os.fsencode(name) + b"\n" for name in names))
            command = [
                self._program,
                f"--file-list={listed}",
                *([f"--database={self._database}"] if self._database else ()),
                "--no-summary",
                "--infected",
                "--stdout",
                # Without these four, ClamAV calls everything clean that is too large or takes too long.
                "--alert-exceeds-max=yes",
                f"--max-filesize={LIMIT}",
                f"--max-scansize={LIMIT * 2 - 1}",
                "--max-scantime=0",
                f"--fail-if-cvd-older-than={OLDEST_DAYS}",
            ]
            done = _run(command, self.name)
        found = re.findall(r"^(.*): (.+) FOUND$", done.stdout, re.M)
        limits = [Path(file).name for file, what in found if "Limits.Exceeded" in what]
        malware = [(Path(file).name, what) for file, what in found if "Limits.Exceeded" not in what]
        if malware:
            raise MalwareFoundError(malware[0][0], malware[0][1], self.name)
        if limits:
            raise ScanFailedError(f"ClamAV could not look at all of {', '.join(limits)}.")
        if done.returncode:
            raise ScanFailedError(f"ClamAV stopped with an error: {_last_line(done)}")


class Defender:
    """Microsoft Defender from the command line, for the release build on Windows. It needs the
    rights of an administrator, so the app itself uses AMSI. Only the code counts, because the
    words follow the language of Windows:
    https://learn.microsoft.com/defender-endpoint/command-line-arguments-microsoft-defender-antivirus
    """

    name = "Microsoft Defender"

    def __init__(self, program: str) -> None:
        self._program = program

    @classmethod
    def find(cls) -> Defender | None:
        data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        newest = sorted((data / "Microsoft/Windows Defender/Platform").glob("*/MpCmdRun.exe"))
        fixed = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Windows Defender")
        found = [*reversed(newest), fixed / "MpCmdRun.exe"]
        return next((cls(str(file)) for file in found if file.is_file()), None)

    def scan(self, files: Sequence[Path]) -> None:
        for file in files:
            command = [self._program, "-Scan", "-ScanType", "3", "-File", str(file.absolute())]
            done = _run([*command, "-DisableRemediation"], self.name)
            if done.returncode:
                raise ScanFailedError(
                    f"{self.name} found something in “{file.name}”, or could not look at it: "
                    f"{_last_line(done)}"
                )


class Amsi:
    name = "The antivirus program of Windows"

    _FOUND = 32768  # AMSI_RESULT_DETECTED
    _BLOCKED = range(16384, 20480)  # AMSI_RESULT_BLOCKED_BY_ADMIN_START to _END
    _NOBODY = 0x80070015  # ERROR_NOT_READY: no program has registered, or it is switched off

    def __init__(self, library: Any, context: Any) -> None:
        self._library = library
        self._context = context

    @classmethod
    def connect(cls) -> Amsi | None:
        try:
            library: Any = ctypes.WinDLL("amsi.dll")  # type: ignore[attr-defined, unused-ignore]
        except (AttributeError, OSError):
            return None
        context = ctypes.c_void_p()
        if library.AmsiInitialize(ctypes.c_wchar_p("Nx FineTuningApp"), ctypes.byref(context)):
            return None
        scanner = cls(library, context)
        return scanner if scanner._ask("test", b"test") is not None else None

    def scan(self, files: Sequence[Path]) -> None:
        for file in files:
            result = self._ask(file.name, file.read_bytes())
            if result is None:
                raise ScanFailedError(f"{self.name} stopped before it saw “{file.name}”.")
            if result >= self._FOUND or result in self._BLOCKED:
                raise MalwareFoundError(file.name, None, self.name)

    def _ask(self, name: str, content: bytes) -> int | None:
        """None when no program answers."""
        if not content:
            return 0
        result = ctypes.c_uint(0)
        code = self._library.AmsiScanBuffer(
            self._context,
            ctypes.c_char_p(content),
            ctypes.c_ulong(len(content)),
            ctypes.c_wchar_p(name),
            None,
            ctypes.byref(result),
        )
        code &= 0xFFFFFFFF
        if code == self._NOBODY:
            return None
        if code:
            raise ScanFailedError(f"{self.name} could not look at “{name}” (0x{code:08X}).")
        return result.value


def _run(command: Sequence[str], name: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            errors="replace",
            timeout=TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise ScanFailedError(
            f"{name} did not finish in {TIMEOUT_SECONDS // 60} minutes."
        ) from None
    except OSError as error:
        raise ScanFailedError(f"{name} could not be started: {error.strerror}.") from None


def _last_line(done: subprocess.CompletedProcess[str]) -> str:
    lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    return lines[-1][:300] if lines else f"code {done.returncode}"

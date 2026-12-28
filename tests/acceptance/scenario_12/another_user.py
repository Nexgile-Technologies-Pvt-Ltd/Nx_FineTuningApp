"""A new user of this Windows computer, for scenario 12 (#215).

The user has no administrator rights, and special letters in the name and in the folder. Microsoft Defender looks at
every file meanwhile. `on_this_computer.py --another-user` uses this. It needs an administrator and a test computer.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

NAME = "Zoë Müller 李"
ROOT = Path(__file__).resolve().parents[3]
LONGEST = 30 * 60
"""Seconds for one program. The virus scanner makes all of them slow."""

ADD = """
Get-LocalUser -Name $env:NX_NAME -ErrorAction SilentlyContinue | Remove-LocalUser
$password = ConvertTo-SecureString $env:NX_PASSWORD -AsPlainText -Force
New-LocalUser -Name $env:NX_NAME -Password $password -PasswordNeverExpires | Out-Null
Add-LocalGroupMember -SID S-1-5-32-545 -Member $env:NX_NAME
(Get-LocalUser -Name $env:NX_NAME).SID.Value
"""
REMOVE = "Remove-LocalUser -Name $env:NX_NAME"
SCAN_EVERYTHING = """
$known = Get-MpPreference
foreach ($kind in 'ExclusionPath', 'ExclusionProcess', 'ExclusionExtension') {
    if ($known.$kind) { $these = @{ $kind = $known.$kind }; Remove-MpPreference @these }
}
Set-MpPreference -DisableRealtimeMonitoring $false
"""
IS_ON = "(Get-MpComputerStatus).RealTimeProtectionEnabled"


@dataclass(frozen=True)
class User:
    password: str
    place: Path
    """A folder where this user and the administrator can write."""

    def run(self, *command: str) -> str:
        """Run a program as this user, and return what it said."""
        said, start = self.place / "said.txt", self.place / "start.cmd"
        said.unlink(missing_ok=True)
        lines = (
            "@echo off",
            "chcp 65001 >nul",  # From here on, this file and all programs speak UTF-8.
            f'set "PATH={os.environ["PATH"]}"',
            "set PYTHONDONTWRITEBYTECODE=1",
            f'cd /d "{ROOT}"',
            f'{subprocess.list2cmdline(command)} > "{said}" 2>&1',
        )
        start.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8", newline="")
        ended = _run_as(NAME, self.password, f'cmd.exe /d /c "{start}"', self.place)
        text = said.read_text("utf-8", "replace") if said.exists() else "It did not start."
        if ended != 0:
            raise subprocess.CalledProcessError(ended, command[-1], text)
        return text


@contextmanager
def another_user() -> Iterator[User]:
    """Add the user, and take the account away afterwards."""
    password = f"{secrets.token_urlsafe(24)}aA1!"
    place = Path(os.environ["PUBLIC"]) / "nx-scenario-12"
    place.mkdir(exist_ok=True)
    sid = _powershell(ADD, NX_NAME=NAME, NX_PASSWORD=password).strip()
    try:
        for folder, right in ((place, "M"), (ROOT, "RX"), (Path(sys.base_prefix), "RX")):
            allow = f"*{sid}:(OI)(CI){right}"
            subprocess.run(["icacls", str(folder), "/grant", allow, "/C", "/Q"], check=False)
        yield User(password, place)
    finally:
        _powershell(REMOVE, NX_NAME=NAME)


def scan_everything() -> None:
    """Switch Microsoft Defender on, without exceptions. GitHub's computers have it switched off.

    When that is forbidden here, the result of the step says that Defender does not look at the files."""
    with suppress(subprocess.CalledProcessError):
        _powershell(SCAN_EVERYTHING)
        end = time.monotonic() + 60
        while _powershell(IS_ON).strip() != "True" and time.monotonic() < end:
            time.sleep(2)


def _powershell(script: str, **env: str) -> str:
    command = f"$ErrorActionPreference = 'Stop'\n{script}"
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **env},
    ).stdout


def _run_as(name: str, password: str, command: str, folder: Path) -> int:
    """Run a program with the rights, the folders and the environment of this user, and return its exit code.

    https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-createprocesswithlogonw
    """
    if sys.platform != "win32":
        raise OSError("This is for Windows.")
    import ctypes
    from ctypes import wintypes

    class StartupInfo(ctypes.Structure):
        _fields_ = (
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            *((name, wintypes.DWORD) for name in ("x", "y", "width", "height")),
            *((name, wintypes.DWORD) for name in ("columns", "rows", "fill", "flags")),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", wintypes.LPVOID),
            *((name, wintypes.HANDLE) for name in ("stdin", "stdout", "stderr")),
        )

    class ProcessInformation(ctypes.Structure):
        _fields_ = (
            ("process", wintypes.HANDLE),
            ("thread", wintypes.HANDLE),
            ("process_id", wintypes.DWORD),
            ("thread_id", wintypes.DWORD),
        )

    with_profile, new_console, unicode_environment = 0x1, 0x10, 0x400
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
    startup, process = StartupInfo(cb=ctypes.sizeof(StartupInfo)), ProcessInformation()
    started = advapi32.CreateProcessWithLogonW(
        *(ctypes.c_wchar_p(name), ctypes.c_wchar_p("."), ctypes.c_wchar_p(password)),
        *(with_profile, None, ctypes.create_unicode_buffer(command)),
        *(new_console | unicode_environment, None, ctypes.c_wchar_p(str(folder))),
        *(ctypes.byref(startup), ctypes.byref(process)),
    )
    if not started:
        raise ctypes.WinError(ctypes.get_last_error())
    if kernel32.WaitForSingleObject(process.process, LONGEST * 1000) != 0:
        subprocess.run(["taskkill", "/PID", str(process.process_id), "/T", "/F"], check=False)
    code = wintypes.DWORD()
    kernel32.GetExitCodeProcess(process.process, ctypes.byref(code))
    return code.value

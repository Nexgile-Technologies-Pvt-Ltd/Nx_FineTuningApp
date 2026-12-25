"""`nx setup`: installs everything the repository needs. Safe to run again at any time."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from .shell import ROOT, STATE, WINDOWS, OutsideError, TaskError, find, pnpm, run, say

MIN_PYTHON = (3, 12)
MIN_NODE = (22, 12)
STAMP = STATE / "installed.json"

LONG_PATH_HELP = r"""Warning: Windows limits paths to 260 characters on this computer.
  Some packages have longer ones. If a step fails with "path too long" or "file not found", turn on long paths.
  In PowerShell as administrator:
    New-ItemProperty -Path HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem `
      -Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force
    git config --global core.longpaths true
  Then sign out and in again.
  More: https://learn.microsoft.com/windows/win32/fileio/maximum-file-path-limitation"""

# Words that uv, pnpm and Node print when they cannot reach the network.
_OFFLINE = re.compile(
    r"dns error|failed to lookup address|ENOTFOUND|EAI_AGAIN|ECONNREFUSED|ENETUNREACH|ETIMEDOUT|ERR_PNPM_NO_OFFLINE"
    r"|ERR_PNPM_META_FETCH_FAIL|network is unreachable|connection refused|error sending request|not cached"
    r"|network was disabled|network connectivity is disabled",
    re.IGNORECASE,
)


def setup(*, ci: bool = False) -> int:
    """Check the computer, then install the Python and TypeScript packages and the desktop window."""
    check_python(sys.version_info[:3])
    check_node(node_version())
    if warning := long_path_warning():
        say(warning)
    install(ci=ci)
    install_electron()
    say(
        "Setup is finished. Next: `uv run nx dev` starts the app, `uv run nx check` runs the checks."
    )
    return 0


def check_python(version: tuple[int, ...]) -> None:
    """Stop when Python is too old."""
    if version[:2] < MIN_PYTHON:
        raise TaskError(
            f"Python {_text(MIN_PYTHON)} is needed, and this is Python {_text(version)}. "
            f"Run `uv python install {_text(MIN_PYTHON)}`, then `uv run nx setup` again."
        )


def node_version() -> tuple[int, ...] | None:
    """Return the version of Node.js, or None when it is not installed."""
    node = find("node")
    if not node:
        return None
    match = re.match(r"v(\d+)\.(\d+)\.(\d+)", run([node, "--version"]).stdout.strip())
    return tuple(int(part) for part in match.groups()) if match else None


def check_node(version: tuple[int, ...] | None) -> None:
    """Stop when Node.js is missing or too old."""
    if version is None or version < MIN_NODE:
        found = "it was not found" if version is None else f"this computer has {_text(version)}"
        raise TaskError(
            f"Node.js {_text(MIN_NODE)} or newer is needed, and {found}. "
            "Get it from https://nodejs.org/en/download, open a new terminal, then run `uv run nx setup` again."
        )


def long_path_warning() -> str | None:
    """Explain the setting when Windows still limits paths to 260 characters."""
    if not WINDOWS or long_paths_enabled():
        return None
    return LONG_PATH_HELP


def long_paths_enabled() -> bool:
    """Read the long path setting from the Windows registry."""
    import importlib

    winreg = importlib.import_module("winreg")
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem"
        ) as key:
            return bool(winreg.QueryValueEx(key, "LongPathsEnabled")[0])
    except OSError:
        return False


def install(*, ci: bool = False) -> None:
    """Install the packages of both lockfiles. An interrupted run is simply continued.

    On GitHub (`ci`) the lockfiles are used as they are, and a failed download is tried once more.
    """
    STAMP.unlink(missing_ok=True)
    uv = find("uv")
    if not uv:
        raise TaskError(
            "uv was not found. Get it from https://docs.astral.sh/uv/getting-started/installation/"
        )
    _install_step(
        "Python packages",
        [
            uv,
            "sync",
            "--all-packages",
            "--all-groups",
            "--inexact",
            *(["--locked"] if ci else []),
        ],
        retry=ci,
    )
    frozen = "--frozen-lockfile" if ci else "--no-frozen-lockfile"
    _install_step("TypeScript packages", [*pnpm(), "install", frozen], retry=ci)
    # mypy remembers which packages were missing, and would keep reporting them.
    shutil.rmtree(STATE / "mypy", ignore_errors=True)
    STAMP.parent.mkdir(parents=True, exist_ok=True)
    STAMP.write_text(json.dumps(lockfile_digests()), encoding="utf-8")


def ensure_installed() -> None:
    """Install again when a lockfile changed since the last time, for example after `git pull`."""
    try:
        known = json.loads(STAMP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = None
    if known != lockfile_digests():
        say("The packages are not installed yet, or a lockfile has changed. Installing.")
        check_node(node_version())
        install()


def lockfile_digests() -> dict[str, str]:
    """Return a digest of each file that decides which packages are needed."""
    names = ["uv.lock", "pnpm-lock.yaml", "pnpm-workspace.yaml", "package.json", "pyproject.toml"]
    files = [ROOT / name for name in names]
    files += sorted([*ROOT.glob("apps/*/package.json"), *ROOT.glob("packages/*/package.json")])
    files += sorted([*ROOT.glob("*/pyproject.toml"), *ROOT.glob("workers/*/pyproject.toml")])
    return {
        file.relative_to(ROOT).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
        for file in files
        if file.exists()
    }


def _install_step(what: str, command: list[str], *, retry: bool = False) -> None:
    say(f"Installing the {what} ...")
    log = STATE / "logs" / f"install-{what.split()[0].lower()}.log"
    result = run(command, log=log)
    if result.returncode != 0 and retry and _OFFLINE.search(result.stdout):
        say("A download failed. Trying once more in 30 seconds.")
        time.sleep(30)
        result = run(command, log=log)
    if result.returncode != 0:
        outside = _OFFLINE.search(result.stdout) is not None
        raise (OutsideError if outside else TaskError)(
            explain_install_failure(what, result.stdout, log)
        )


def explain_install_failure(what: str, output: str, log: Path) -> str:
    """Turn the output of a failed install into one message."""
    if _OFFLINE.search(output):
        return (
            f"The {what} could not be downloaded, because this computer cannot reach the package server. "
            "Connect to the internet (or check your proxy settings), then run `uv run nx setup` again. "
            f"It continues where it stopped. Details: {log}"
        )
    tail = "\n".join(f"    {line}" for line in output.strip().splitlines()[-12:])
    return f"The {what} could not be installed. Last lines:\n{tail}\nFull output: {log}"


def electron_folder() -> Path:
    """Return the folder of the Electron package."""
    return ROOT / "apps" / "desktop" / "node_modules" / "electron"


def electron_ready() -> bool:
    """Say whether the desktop window can start."""
    folder = electron_folder()
    try:
        program = (folder / "path.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return (folder / "dist" / program).exists()


def install_electron() -> None:
    """Download the desktop window. Without it, the app still runs in a browser with `nx dev --web`."""
    if electron_ready() or os.environ.get("NX_SKIP_ELECTRON") == "1":
        return
    say("Downloading the desktop window (Electron) ...")
    log = STATE / "logs" / "install-electron.log"
    node = find("node")
    assert node
    result = run([node, electron_folder() / "install.js"], log=log)
    if result.returncode != 0 or not electron_ready():
        shutil.rmtree(electron_folder() / "dist", ignore_errors=True)
        say(
            "Warning: the desktop window (Electron) could not be downloaded from github.com. "
            "`uv run nx dev --web` shows the same screens in a browser. "
            f"To try again, run `uv run nx setup`. Details: {log}"
        )


def _text(version: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version)

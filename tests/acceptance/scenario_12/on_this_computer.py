"""Scenario 12 on the computer where it runs: install the app, use it, update it and remove it (#215).

uv run python apps/desktop/build/package.py                          makes the installers, or put those of a release
                                                                     into apps/desktop/dist/installers/<target>
uv run python tests/acceptance/scenario_12/on_this_computer.py       tries them
uv run python tests/acceptance/scenario_12/side_by_side.py <folder>  shows the results of several computers

Use a test computer, because this installs and removes the real app. On Linux it needs Docker and root.
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[3]
BUILD = ROOT / "apps" / "desktop" / "build"
INSTALLERS = ROOT / "apps" / "desktop" / "dist" / "installers"
RESULT = ROOT / ".nx" / "acceptance" / "scenario_12.json"


class NotRun(Exception):
    """This step cannot run here. The text says why."""


@dataclass(frozen=True)
class Entry:
    """One line of the result, in the format of tests/acceptance/support/reporter.ts."""

    test: str
    outcome: str
    seconds: float = 0
    reason: str = ""
    standIns: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def main() -> int:
    entries = [try_step(name, step) for name, step in steps()]
    passed = all(entry.outcome != "failed" for entry in entries)
    report = {
        "scenario": "scenario_12",
        "result": "passed" if passed else "failed",
        "at": datetime.now(UTC).isoformat(),
        "app": "installed app",
        "commit": _output("git", "rev-parse", "--short", "HEAD") or "unknown",
        "system": system(),
        "tests": [asdict(entry) for entry in entries],
    }
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for entry in entries:
        print(f"{entry.outcome:8} {entry.test} ({entry.seconds} s) {entry.reason}")
    return 0 if passed else 1


def steps() -> list[tuple[str, Callable[[], list[str]]]]:
    """The steps in their order. Each one returns notes for the result."""
    found: list[tuple[str, Callable[[], list[str]]]]
    if sys.platform == "linux":
        packages = sorted(
            file for kind in ("deb", "rpm", "AppImage") for file in INSTALLERS.glob(f"*/*.{kind}")
        )
        found = [
            (f"Install, first start, uninstall: {file.suffix[1:]}", partial(linux, file))
            for file in packages
        ] or [("Install, first start, uninstall", no_installer)]
    else:
        found = [("Install, first start, install over the running app, uninstall", here)]
    return [
        *found,
        ("Update from the version before", waits_for(40, "updates are")),
        ("Open a workspace that was made on the other systems", waits_for(41, "backup files are")),
    ]


def try_step(name: str, step: Callable[[], list[str]]) -> Entry:
    began = time.monotonic()
    outcome, reason, notes = "passed", "", []
    try:
        notes = step()
    except NotRun as why:
        outcome, reason = "not run", str(why)
    except subprocess.CalledProcessError as error:
        outcome, reason = "failed", last_line(error.output)
    return Entry(name, outcome, round(time.monotonic() - began, 1), reason, notes=notes)


# --- The steps -----------------------------------------------------------------------------------------------


def no_installer() -> list[str]:
    raise NotRun("there is no installer in apps/desktop/dist/installers")


def linux(package: Path) -> list[str]:
    """The user in the container is called "Zoë Müller 李" and has no administrator rights."""
    root = [] if os.geteuid() == 0 else ["sudo"]
    _run([*root, sys.executable, str(BUILD / "check_linux.py"), str(package)])
    return ["As a user without rights and with special letters in the name"]


def here() -> list[str]:
    if not any(INSTALLERS.glob("*/*.exe" if sys.platform == "win32" else "*/*.dmg")):
        no_installer()
    _run([sys.executable, str(BUILD / "check_here.py")])
    return [rights(), *([defender()] if sys.platform == "win32" else [])]


def waits_for(issue: int, what: str) -> Callable[[], list[str]]:
    def step() -> list[str]:
        raise NotRun(f"{what} not built yet (#{issue})")

    return step


# --- What this computer is ------------------------------------------------------------------------------------


def rights() -> str:
    """Whether this user could have used administrator rights. The installer must not need them."""
    if sys.platform == "win32":
        import ctypes

        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    else:
        admin = "admin" in _output("id", "-Gn").split()
    return "The user is an administrator" if admin else "The user has no administrator rights"


def defender() -> str:
    """Whether the virus scanner of Windows looks at each file."""
    asked = "(Get-MpComputerStatus).RealTimeProtectionEnabled"
    state = _output("powershell", "-NoProfile", "-Command", asked)
    return f"Microsoft Defender looks at each file: {state or 'unknown'}"


def system() -> dict[str, str]:
    return {
        "system": f"{_name()} ({platform.machine()})",
        "processor": f"{platform.processor() or platform.machine()}, {psutil.cpu_count()} cores",
        "memory": f"{round(psutil.virtual_memory().total / 2**30)} GB",
        "gpu": _output("nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader")
        or "none found",
    }


def _name() -> str:
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if sys.platform == "win32":
        return f"Windows {platform.release()} {platform.version()}"
    return platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")


# --- Programs -----------------------------------------------------------------------------------------------


def _run(command: Sequence[str]) -> None:
    subprocess.run(
        command,
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _output(*command: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, cwd=ROOT, check=True)
    except (OSError, subprocess.CalledProcessError):
        return ""
    return done.stdout.strip()


def last_line(output: str | None) -> str:
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    return lines[-1] if lines else "it ended without a message"


if __name__ == "__main__":
    sys.exit(main())

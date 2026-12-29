"""Scenario 12 on the computer where it runs: install the app, use it, update it and remove it (#215).

uv run python apps/desktop/build/package.py                          makes the installers, or put those of a release
                                                                     into apps/desktop/dist/installers/<target>
uv run python tests/acceptance/scenario_12/on_this_computer.py       tries them
... on_this_computer.py --another-user                               tries them again on Windows, as a new user without
                                                                     rights, after the line above (`another_user.py`)
... on_this_computer.py --make <folder>                              makes a workspace, for the other systems
... on_this_computer.py --open <folder>                              opens all workspaces in it and its subfolders
uv run python tests/acceptance/scenario_12/side_by_side.py <folder>  shows the results of several computers

Use a test computer, because this installs and removes the real app. On Linux it needs Docker and root. With the files
of scenario 2 in the folder NX_OFFLINE_FILES, its long path runs too (`../scenario_02/README.md`).
"""

from __future__ import annotations

import argparse
import importlib
import io
import json
import os
import platform
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import psutil
from nx_tasks.client import build_client
from nx_tasks.shell import pnpm

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
DESKTOP = ROOT / "apps" / "desktop"
BUILD = DESKTOP / "build"
INSTALLERS = DESKTOP / "dist" / "installers"
ENGINES = DESKTOP / "dist" / "engine"
RESULTS = ROOT / ".nx" / "acceptance"
sys.path.insert(0, str(HERE))
another_user = importlib.import_module("another_user")
SYSTEMS = {"linux": "Linux", "win32": "Windows", "darwin": "macOS"}
"""As Python and Node.js call them, and as people do."""
SLOW = ("--timeout", "120000")
"""A Mac of GitHub needs more than the usual 40 seconds for a backup and for a restore."""
SCREEN_TESTS = (
    "exec",
    "playwright",
    "test",
    "-c",
    "src/main/e2e",
    "--trace",
    "off",
    "--reporter",
    "line",
)

type Step = tuple[str, Callable[[], list[str]]]
"""Its name, and what it does. It returns notes for the result."""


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
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--make", type=Path, metavar="FOLDER", help="make a workspace there")
    parser.add_argument("--open", type=Path, metavar="FOLDER", help="open the workspaces there")
    parser.add_argument("--another-user", action="store_true", help="as a new user, on Windows")
    parser.add_argument("--rights", action="store_true", help="only say what this user may do")
    options = parser.parse_args()
    if options.rights:
        print(rights())
        return 0
    if isinstance(sys.stdout, io.TextIOWrapper):
        # The screen of Windows does not know every character. The files keep them all.
        sys.stdout.reconfigure(errors="replace")
    steps: list[Step]
    if options.make:
        name, steps = "make", [(MADE, partial(make_workspace, options.make.resolve()))]
    elif options.open:
        name, steps = "open", open_steps(options.open.resolve())
    elif options.another_user:
        name, steps = "another_user", another_user_steps()
    else:
        name, steps = "install", install_steps()
    entries = [try_step(what, step) for what, step in steps]
    passed = all(entry.outcome != "failed" for entry in entries)
    report = {
        "scenario": "scenario_12",
        "result": "passed" if passed else "failed",
        "at": datetime.now(UTC).isoformat(),
        "app": "app from the source code" if name in ("make", "open") else "installed app",
        "commit": _output("git", "rev-parse", "--short", "HEAD") or "unknown",
        "system": system(),
        "tests": [asdict(entry) for entry in entries],
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    (RESULTS / f"scenario_12_{name}.json").write_text(text, encoding="utf-8")
    for entry in entries:
        print(f"{entry.outcome:8} {entry.test} ({entry.seconds} s) {entry.reason}")
    return 0 if passed else 1


def install_steps() -> list[Step]:
    """Everything that one computer can do alone."""
    found: list[Step]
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
        ("Scenario 2 with the engine of the installer", scenario_2),
        ("Update from the version before", update),
    ]


def another_user_steps() -> list[Step]:
    """They use the installers of the steps above, also the two versions of the update."""
    who = f"as “{another_user.NAME}”, a new user without rights"
    return [
        (
            f"Install, first start, uninstall: {who}",
            partial(as_another_user, BUILD / "check_here.py"),
        ),
        (
            f"Update from the version before: {who}",
            partial(as_another_user, HERE / "update_windows.py", "--built"),
        ),
    ]


def as_another_user(script: Path, *options: str) -> list[str]:
    if sys.platform != "win32":
        raise NotRun("this is for Windows. On Linux, every step runs as such a user")
    another_user.scan_everything()
    with another_user.another_user() as user:
        python = (sys.executable, "-X", "utf8")
        who = user.run(*python, str(HERE / "on_this_computer.py"), "--rights").strip()
        notes = [who, defender()]
        print(*notes, sep="\n")  # The result has no notes when the step fails.
        user.run(*python, str(script), *options)
    return notes


def try_step(name: str, step: Callable[[], list[str]]) -> Entry:
    began = time.monotonic()
    outcome, reason, notes = "passed", "", []
    try:
        notes = step()
    except NotRun as why:
        outcome, reason = "not run", str(why)
    except subprocess.CalledProcessError as error:
        # GitHub reads only one line of an error, so the scripts of the installers write "%0A" there.
        said = str(error.output or "").replace("%0A", "\n")
        outcome, reason = "failed", last_line(said)
        keep(name, said)
        close_the_app()
    return Entry(name, outcome, round(time.monotonic() - began, 1), reason, notes=notes)


def close_the_app() -> None:
    """A step that failed may leave the app open, and the next step would talk to that one: both use the same port."""
    if sys.platform == "win32":
        app = "Nx FineTuningApp.exe"
        subprocess.run(["taskkill", "/IM", app, "/T", "/F"], check=False, capture_output=True)


def keep(name: str, output: str) -> None:
    """Everything that a failed step said, as a file beside the result. Its end is on the screen too."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    file = RESULTS / f"scenario_12_{re.sub(r'[^a-z0-9]+', '_', name.lower())}.log"
    file.write_text(output, encoding="utf-8")
    print(f"--- {name}: the end of {file.name}", *output.splitlines()[-60:], "---", sep="\n")


# --- The steps -----------------------------------------------------------------------------------------------


def no_installer() -> list[str]:
    raise NotRun("there is no installer in apps/desktop/dist/installers")


def linux(package: Path) -> list[str]:
    """The user in the container is called "Zoë Müller 李" and has no administrator rights."""
    if sys.platform != "linux":
        return no_installer()
    root = [] if os.geteuid() == 0 else ["sudo"]
    _run([*root, sys.executable, str(BUILD / "check_linux.py"), str(package)])
    return ["As a user without rights and with special letters in the name"]


def here() -> list[str]:
    if not any(INSTALLERS.glob("*/*.exe" if sys.platform == "win32" else "*/*.dmg")):
        no_installer()
    _run([sys.executable, str(BUILD / "check_here.py")])
    return [rights(), *([defender()] if sys.platform == "win32" else [])]


def scenario_2() -> list[str]:
    """The engine and its Python are those that the installer carries, and the browser is the one of the tests."""
    bundled = [*ENGINES.glob("*/python/bin/python3.12"), *ENGINES.glob("*/python/python.exe")]
    if not bundled:
        raise NotRun("there is no engine in apps/desktop/dist/engine")
    options = ["2", "--enable", "datasets", "--python", str(bundled[0])]
    _run([sys.executable, "tests/acceptance/run.py", *options])
    report = json.loads((RESULTS / "scenario_02.json").read_text(encoding="utf-8"))
    return [f"Not run: {it['test']}" for it in report["tests"] if it["outcome"] == "not run"]


def update() -> list[str]:
    """Several real versions, with a power cut, faulty versions and the way back on Linux."""
    if sys.platform == "darwin":
        raise NotRun("macOS replaces only an app that is signed with a certificate of Apple (#39)")
    if not any(ENGINES.iterdir() if ENGINES.is_dir() else ()):
        raise NotRun("there is no engine in apps/desktop/dist/engine")
    if sys.platform == "win32":
        _run([sys.executable, str(HERE / "update_windows.py")])
        return ["From a file"]
    # `sudo` would forget where Node.js is.
    root = [] if os.geteuid() == 0 else ["sudo", "env", f"PATH={os.environ['PATH']}"]
    try:
        _run([*root, sys.executable, str(BUILD / "check_update.py")])
    finally:
        if root:
            give_back()
    return [
        "The AppImage, from a file, also with a power cut, two faulty versions and the way back"
    ]


def give_back() -> None:
    """What `sudo` has built belongs to root. The next steps build in the same folders."""
    if sys.platform == "win32":
        return
    owner = f"{os.getuid()}:{os.getgid()}"
    folders = [str(folder) for folder in (ROOT / "apps", ROOT / "packages", ROOT / ".nx")]
    _run(["sudo", "chown", "--recursive", "--no-dereference", "--from=0", owner, *folders])


# --- A workspace that moves between the systems ----------------------------------------------------------------

MADE = "Make a workspace for the other systems"


def make_workspace(folder: Path) -> list[str]:
    """The test of the backup (#41) makes one on the screens, and leaves its encrypted file here."""
    build_window()
    only = ("-g", "a workspace goes to a new computer", *SLOW)
    _run(
        [*pnpm(), "--dir", str(DESKTOP), *SCREEN_TESTS, "backup", *only], NX_BACKUP_OUT=str(folder)
    )
    if not (folder / "facts.json").is_file():
        raise NotRun("the test made no backup")
    return []


def open_steps(folder: Path) -> list[Step]:
    """One for each system, also when nothing came from it."""
    found = {}
    for file in sorted(folder.glob("**/facts.json")):
        found[json.loads(file.read_text(encoding="utf-8"))["system"]] = file.parent
    if found:
        build_window()
    return [
        (f"Open a workspace that was made on {name}", partial(open_workspace, found.get(key)))
        for key, name in SYSTEMS.items()
    ]


def open_workspace(folder: Path | None) -> list[str]:
    """The test compares the projects, the lines, every row of a dataset, and the digest of each file."""
    if folder is None:
        raise NotRun("no workspace came from there")
    only = ("-g", "a backup from another system", *SLOW)
    said = _run(
        [*pnpm(), "--dir", str(DESKTOP), *SCREEN_TESTS, "backup", *only], NX_BACKUP_IN=str(folder)
    )
    if "1 passed" not in said:
        raise NotRun(last_line(said))
    return []


def build_window() -> None:
    build_client()
    _run([*pnpm(), "--dir", str(DESKTOP), "run", "build"])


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


def _run(command: Sequence[str], **env: str) -> str:
    return subprocess.run(
        command,
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **env},
    ).stdout


def _output(*command: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, cwd=ROOT, check=True)
    except (OSError, subprocess.CalledProcessError):
        return ""
    return done.stdout.strip()


def last_line(output: str | None) -> str:
    """Return the line that names the error. Node.js writes its version and more after it."""
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    named = [line for line in lines if re.match(r"(\w+\.)*\w*(Error|Exception)( \[\w+\])?: ", line)]
    return (named or lines or ["it ended without a message"])[-1][:500]


if __name__ == "__main__":
    sys.exit(main())

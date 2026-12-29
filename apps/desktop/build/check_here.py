"""Installs a finished installer on this Windows or macOS computer, uses it, and removes it.

    uv run python apps/desktop/build/check_here.py                    # a test build
    uv run python apps/desktop/build/check_here.py --signed           # and check the signature
    uv run python apps/desktop/build/check_here.py --all-users        # as an administrator or root

Use a test computer, because it installs and removes the real app. Only `--all-users`, which tries
the installer for management tools, needs administrator rights. For Linux there is
`check_linux.py`, which uses a clean container.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BUILD = Path(__file__).resolve().parent
INSTALLERS = BUILD.parent / "dist" / "installers"
PORT = "9222"
NAME = "Nx FineTuningApp"
IN_USE = 1618  # Only the installer of Windows says why: ERROR_INSTALL_ALREADY_RUNNING.
ENCRYPTION = "from nx_engine.modules.security.encryption import database; database.check_library()"


class Windows:
    installer = next((INSTALLERS / "win-x64").glob("*-win-x64.exe"), None)
    data = Path(os.environ.get("LOCALAPPDATA", "")) / NAME
    folder = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "nx-finetuningapp"
    program = folder / f"{NAME}.exe"
    python = folder / "resources" / "engine" / "python" / "python.exe"

    def install(self) -> None:
        run(str(self.installer), "/S")

    def remove(self) -> None:
        # `_?=` keeps the uninstaller in its place, so that its end can be awaited. It comes last, and without quotes
        # even when the folder has a space in its name: https://nsis.sourceforge.io/Docs/Chapter3.html
        run(str(self.folder / f"Uninstall {NAME}.exe"), "/S", last=f"_?={self.folder}")
        left = [
            file.name for file in self.folder.glob("*") if not file.name.startswith("Uninstall")
        ]
        expect(not left, f"Files are left: {left}")
        shutil.rmtree(self.folder)

    def processes(self) -> str:
        find = f"Get-CimInstance Win32_Process | Where-Object {{ $_.Path -like '{self.folder}*' }}"
        return run("powershell", "-NoProfile", "-Command", f"{find} | ForEach-Object Path")

    def check_signature(self) -> None:
        for file in (self.installer, self.program, *self.folder.rglob("python*.exe")):
            command = (
                f"$s = Get-AuthenticodeSignature -LiteralPath '{file}';"
                ' "$($s.Status) $($s.TimeStamperCertificate -ne $null)"'
            )
            state = run("powershell", "-NoProfile", "-Command", command).strip()
            expect(state == "Valid True", f"{file} has no valid signature with a time: {state}")


class WindowsForAll(Windows):
    installer = next((INSTALLERS / "win-x64").glob("*-all-users.exe"), None)
    folder = Path(os.environ.get("PROGRAMFILES", "")) / NAME
    program = folder / f"{NAME}.exe"
    python = folder / "resources" / "engine" / "python" / "python.exe"

    def remove(self) -> None:
        run(str(self.installer), "/S", "--remove")
        expect(not self.folder.exists(), f"The folder is left: {self.folder}")
        # A management tool asks for the state that it wants, so a second time is no mistake.
        run(str(self.installer), "/S", "--remove")

    def check_refusal(self) -> None:
        for more in ((), ("--remove",)):
            done = subprocess.run([str(self.installer), "/S", *more], check=False)
            expect(done.returncode == IN_USE, f"It ended with {done.returncode}, not {IN_USE}.")


class Mac:
    installer = next((INSTALLERS / "mac-arm64").glob("*.dmg"), None)
    data = Path.home() / "Library" / "Application Support" / NAME
    folder = Path.home() / "Applications" / f"{NAME}.app"
    program = folder / "Contents" / "MacOS" / NAME
    python = folder / "Contents" / "Resources" / "engine" / "python" / "bin" / "python3.12"

    def install(self) -> None:
        # What a person does who opens the DMG and moves the app into their own folder.
        with tempfile.TemporaryDirectory() as place:
            run(
                "hdiutil",
                "attach",
                "-nobrowse",
                "-readonly",
                "-mountpoint",
                place,
                str(self.installer),
            )
            try:
                stop(self.program)
                shutil.rmtree(self.folder, ignore_errors=True)
                run("ditto", f"{place}/{NAME}.app", str(self.folder))
            finally:
                run("hdiutil", "detach", place)
        run("codesign", "--verify", "--deep", "--strict", str(self.folder))

    def remove(self) -> None:
        shutil.rmtree(self.folder)

    def processes(self) -> str:
        lines = run("ps", "-axww", "-o", "command=").splitlines()
        return "\n".join(line for line in lines if line.startswith(str(self.folder)))

    def check_signature(self) -> None:
        run("spctl", "--assess", "--type", "execute", "--verbose=2", str(self.folder))
        run("xcrun", "stapler", "validate", str(self.folder))


class MacForAll(Mac):
    installer = next((INSTALLERS / "mac-arm64").glob("*.pkg"), None)
    folder = Path("/Applications") / f"{NAME}.app"
    program = folder / "Contents" / "MacOS" / NAME
    python = folder / "Contents" / "Resources" / "engine" / "python" / "bin" / "python3.12"

    def install(self) -> None:
        run("installer", "-pkg", str(self.installer), "-target", "/")
        run("codesign", "--verify", "--deep", "--strict", str(self.folder))

    def remove(self) -> None:
        shutil.rmtree(self.folder)
        run("pkgutil", "--forget", "com.nexgile.nxfinetuning")

    def check_refusal(self) -> None:
        command = ["installer", "-pkg", str(self.installer), "-target", "/"]
        expect(subprocess.run(command, check=False).returncode != 0, "It replaced an open app.")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--signed", action="store_true", help="The build has to carry a signature")
    parser.add_argument("--picture", type=Path, help="Save what the window shows")
    parser.add_argument("--all-users", action="store_true", help="The one for management tools")
    options = parser.parse_args()
    computer: Windows | Mac
    if options.all_users:
        computer = MacForAll() if sys.platform == "darwin" else WindowsForAll()
    else:
        computer = Mac() if sys.platform == "darwin" else Windows()
    if computer.installer is None:
        raise SystemExit("There is no installer yet. Run package.py first.")

    computer.install()
    if options.signed:
        computer.check_signature()
    run(str(computer.python), "-I", "-c", ENCRYPTION)
    use(computer, options.picture)
    make_workspace()
    say("Installing it again while it runs ...")
    if isinstance(computer, WindowsForAll | MacForAll):
        computer.check_refusal()
        stop(computer.program)
        wait_for_the_end(computer)
    computer.install()
    wait_for_the_end(computer)
    use(computer, None)
    stop(computer.program)
    wait_for_the_end(computer)
    workspace = next((computer.data / "workspaces").glob("*/workspace.db"))
    expect(workspace.stat().st_size > 0, "There is no workspace.")
    computer.remove()
    expect(workspace.stat().st_size > 0, "The workspace is gone.")
    say(f"{computer.installer.name} works on this computer.")


def use(computer: Windows | Mac, picture: Path | None) -> None:
    subprocess.Popen(
        [str(computer.program), f"--remote-debugging-port={PORT}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    check = ["node", str(BUILD / "check_installed.mjs"), PORT]
    say(run(*check, *([str(picture)] if picture else [])).strip())


def make_workspace() -> None:
    """The app makes none by itself: a new user gives the first one a name."""
    body = json.dumps(
        {"method": "POST", "path": "/api/v1/core/workspaces", "json": {"name": "Claims"}}
    )
    code = f"return (await nx.api.request({body})).ok;"
    run("node", str(BUILD / "in_page.mjs"), PORT, code)


def stop(program: Path) -> None:
    if program.exists():
        run(str(program), "--quit")


def wait_for_the_end(computer: Windows | Mac) -> None:
    deadline = time.monotonic() + 40
    while left := computer.processes().strip():
        expect(time.monotonic() < deadline, f"Something still runs:\n{left}")
        time.sleep(1)


def expect(good: bool, problem: str) -> None:
    if not good:
        # GitHub shows this line on the page of the run.
        raise SystemExit(f"::error::{problem}" if os.environ.get("GITHUB_ACTIONS") else problem)


def run(*command: str, last: str = "") -> str:
    """`last` is an option for Windows that must not get quotes."""
    line = f"{subprocess.list2cmdline(command)} {last}" if last else command
    done = subprocess.run(
        line, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False
    )
    text = done.stdout.replace("\n", "%0A" if os.environ.get("GITHUB_ACTIONS") else "\n")
    expect(done.returncode == 0, f"`{' '.join(command)}` ended with {done.returncode}: {text}")
    return done.stdout


def say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()

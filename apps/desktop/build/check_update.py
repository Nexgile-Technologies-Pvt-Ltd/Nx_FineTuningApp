"""Updates a real AppImage in a clean Linux without a network, breaks things on the way, and goes back.

    uv run python apps/desktop/build/engine.py          # once
    uv run python apps/desktop/build/check_update.py
    uv run python apps/desktop/build/check_update.py --keep   # with the versions built before

It needs Docker and root, like `check_linux.py`. It builds four versions of the app, which differ
only in their engine, and signs them with a key that it makes for this run:

- 0.1.0, the one that is installed
- 0.1.1, which changes the database
- 0.1.2, which fails while it changes the database
- 0.1.3, whose engine does not start
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import package
from check_linux import DATA, PORT, USER_HOME, Computer, expect, run, say
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nx_engine.modules.security.supply import release, signing

import engine

WORK = engine.DESKTOP / "dist" / "update-check"
TARGET = "linux-x64"
STICK = "/media/USB stick"
MIGRATIONS = "python/lib/python3.12/site-packages/nx_engine/modules/hello/migrations"
MIGRATION = '''"""Made by check_update.py"""

import sqlalchemy as sa
from alembic import op

revision = "hello_{number:04}"
down_revision = "hello_{before:04}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("hello_test_{number}", sa.Column("id", sa.Text(), primary_key=True))
{more}

def downgrade() -> None:
    op.drop_table("hello_test_{number}")
'''


def migrate(folder: Path, number: int, more: str = "") -> None:
    text = MIGRATION.format(number=number, before=number - 1, more=more)
    (folder / MIGRATIONS / f"hello_{number:04}_test.py").write_text(text, "utf-8")


def no_change(folder: Path) -> None:
    pass


def changes_the_database(folder: Path) -> None:
    migrate(folder, 2)


def fails_in_the_database(folder: Path) -> None:
    migrate(folder, 2)
    migrate(folder, 3, more='    raise ValueError("a fault in this version")\n')


def does_not_start(folder: Path) -> None:
    program = folder / "python/lib/python3.12/site-packages/nx_engine/__main__.py"
    for compiled in (program.parent / "__pycache__").glob("__main__.*"):
        compiled.unlink()
    program.write_text('raise SystemExit("a fault in this version")\n', "utf-8")


VERSIONS: dict[str, Callable[[Path], None]] = {
    "0.1.0": no_change,
    "0.1.1": changes_the_database,
    "0.1.2": fails_in_the_database,
    "0.1.3": does_not_start,
}


class Key:
    """A key pair for one run. The private part is written nowhere."""

    def __init__(self) -> None:
        self.private = Ed25519PrivateKey.generate()
        public = self.private.public_key()
        self.id = signing.key_id(public)
        self.public = base64.b64encode(public.public_bytes_raw()).decode()

    def sign(self, folder: Path, version: str) -> None:
        keys = [signing.PublicKey(self.id, self.public, signing.Role.CURRENT, "2026-01-01")]
        build = release.Build("made by check_update.py", "none")
        now = datetime.now(UTC)
        release.make(folder, version, build, now, checked={}, private=self.private, keys=keys)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--keep", action="store_true", help="Use the versions built before")
    parser.add_argument("--on", default="ubuntu:24.04")
    options = parser.parse_args()
    if not options.keep:
        build_versions()
    computer = Computer(options.on)
    try:
        Check(computer).run()
    finally:
        computer.remove()
    say("Updates of the AppImage work.")


def build_versions() -> None:
    shutil.rmtree(WORK, ignore_errors=True)
    key, stranger = Key(), Key()
    package.pnpm("exec", "electron-vite", "build")
    for version, change in VERSIONS.items():
        say(f"Building {version} ...")
        changed = WORK / "engine"
        shutil.rmtree(changed, ignore_errors=True)
        shutil.copytree(engine.DESKTOP / "dist" / "engine" / TARGET, changed, symlinks=True)
        change(changed)
        engine.write_records(TARGET, changed, version)
        out = WORK / "out"
        package.pnpm(
            *("exec", "electron-builder", "--linux", "AppImage", "--publish", "never"),
            *("--config", "build/electron-builder.mjs"),
            f"--config.extraMetadata.version={version}",
            f"--config.directories.output={out.relative_to(engine.DESKTOP).as_posix()}",
            env={
                "NX_SIGN": "0",
                "NX_ENGINE_FOLDER": str(changed),
                "NX_UPDATE_TEST_KEY": f"{key.id}:{key.public}",
            },
        )
        folder = WORK / version
        folder.mkdir()
        shutil.move(image_in(out), folder)
        shutil.rmtree(out)
        key.sign(folder, version)
    shutil.rmtree(WORK / "engine")
    # The same installer, but the record says so with the key of somebody else.
    wrong = WORK / "signed by a stranger"
    shutil.copytree(WORK / "0.1.1", wrong)
    stranger.sign(wrong, "0.1.1")
    changed_byte = WORK / "one changed byte"
    shutil.copytree(WORK / "0.1.1", changed_byte)
    with image_in(changed_byte).open("r+b") as file:
        file.seek(100_000_000)
        before = file.read(1)
        file.seek(100_000_000)
        file.write(bytes([before[0] ^ 1]))


def image_in(folder: Path) -> Path:
    return next(folder.glob("*.AppImage"))


class Check:
    def __init__(self, computer: Computer) -> None:
        self.computer = computer

    def run(self) -> None:
        computer = self.computer
        computer.root(f"mkdir -p '{STICK}'")
        for folder in WORK.iterdir():
            run("docker", "cp", str(folder), f"{computer.id}:{STICK}/{folder.name}")
        computer.user("mkdir Desktop")
        computer.user(f"cp '{STICK}'/0.1.0/*.AppImage 'Desktop/My app.AppImage'")
        computer.sign_in()

        say("- a folder where only an administrator may write")
        computer.user("rm -rf Admin; mkdir Admin; ln Desktop/*.AppImage Admin/")
        computer.root(f"cd '{USER_HOME}' && chown root:root Admin && chmod 755 Admin")
        self.start("0.1.0", "Admin/My app.AppImage")
        expect(self.state()["blocked"] == "administrator", str(self.state()))

        self.start("0.1.0")
        self.create_workspace()
        self.greet("Before")
        self.refuses("signed by a stranger", "update.not_trusted")
        self.refuses("one changed byte", "update.file_changed")

        say("- the power goes off while the new version is written")
        self.take("0.1.1")
        self.ask_to_install()
        self.power_cut("'Desktop/My app.AppImage.new.part'")
        self.start("0.1.0")
        state = self.state()
        expect(state["news"]["kind"] == "not_installed", f"No word about the cut: {state}")
        self.expect_greetings("Before")
        self.expect_one_file()

        say("- the update")
        self.take("0.1.1")
        self.ask_to_install()
        self.wait_for("0.1.1")
        self.start("0.1.1")
        state = self.state()
        expect(state["news"] == {"kind": "updated", "from": "0.1.0", "to": "0.1.1"}, str(state))
        self.expect_greetings("Before")
        self.greet("After")

        say("- the user goes back")
        self.computer.in_page("return void nx.updates.goBack();")
        self.wait_for("0.1.0")
        self.start("0.1.0")
        news = self.state()["news"]
        expect(news["kind"] == "went_back" and news["asked"], str(news))
        expect([one["name"] for one in news["restored"]] == ["Claims"], str(news))
        self.expect_greetings("Before")

        say("- the update once more, although this version was left before")
        self.take("0.1.1")
        self.ask_to_install()
        self.wait_for("0.1.1")
        self.start("0.1.1")
        self.expect_greetings("Before")

        for version, fault in (
            ("0.1.2", "cannot open the workspace"),
            ("0.1.3", "cannot start its engine"),
        ):
            say(f"- {version} {fault}, and the app returns by itself")
            self.take(version)
            self.ask_to_install()
            self.wait_for(version)
            self.wait_for("0.1.1")
            self.start("0.1.1")
            news = self.state()["news"]
            expect(news["kind"] == "went_back" and not news["asked"], str(news))
            expect(news["from"] == version and news["failed"] == [], str(news))
            say(f"  because of {news['reason']}, put back: {news['restored']}")
            self.expect_greetings("Before")
        self.expect_one_file()

    # --- The app from the outside ---

    def app(self, arguments: str, file: str = "Desktop/My app.AppImage") -> str:
        return self.computer.user(f"'./{file}' {arguments}", False)

    def start(self, version: str, file: str = "Desktop/My app.AppImage") -> None:
        """Start it with a port for this check. An app that restarted by itself has none."""
        self.app("--quit")
        self.wait_until(lambda: self.processes() == "", "The app did not stop.")
        port = f"--remote-debugging-port={PORT}"
        self.app(f"{port} >start.log 2>&1 &", file)
        got = self.computer.in_page(
            "return (await nx.engine.state()).status === 'ready' && (await nx.app.info()).version"
        )
        expect(got == version, f"Version {got} runs instead of {version}.")

    def processes(self) -> str:
        return self.computer.user("pgrep -af '/tmp/[.]mount_|[n]x_engine'", check=False)

    def state(self) -> dict[str, Any]:
        state: dict[str, Any] = self.computer.in_page("return await nx.updates.state()")
        return state

    def create_workspace(self) -> None:
        self.computer.request("POST", "/api/v1/core/workspaces", {"name": "Claims"})

    def greet(self, name: str) -> None:
        self.computer.request("POST", "/api/v1/hello/greetings", {"name": name})

    def expect_greetings(self, *names: str) -> None:
        found = {
            one["name"] for one in self.computer.request("GET", "/api/v1/hello/greetings")["items"]
        }
        expect(found == set(names), f"The workspace holds {found} instead of {set(names)}.")

    def choose(self, folder: str) -> dict[str, Any]:
        """What "Update from a file" does after the file was chosen."""
        file = self.computer.user(f"ls '{STICK}/{folder}'/*.AppImage").strip()
        state: dict[str, Any] = self.computer.in_page(
            f"""
            const [file] = await nx.files.fromDrop([await chosen({json.dumps(file)})]);
            return await nx.updates.fromFile(file.id);
            """
        )
        return state

    def take(self, version: str) -> None:
        state = self.choose(version)
        expect(state["step"] == "ready" and state["problem"] is None, str(state))

    def refuses(self, folder: str, code: str) -> None:
        state = self.choose(folder)
        say(f"- {folder}: {(state['problem'] or {}).get('code')}")
        expect((state["problem"] or {}).get("code") == code, str(state))
        expect(state["step"] == "idle", str(state))
        self.expect_greetings("Before")

    def ask_to_install(self) -> None:
        self.computer.user(f": > '{DATA}/logs/desktop.log'")
        self.computer.in_page("return void nx.updates.install();")

    def power_cut(self, moment: str) -> None:
        """Ends every program of the user in the moment when this file is there."""
        done = self.computer.root(
            f"cd '{USER_HOME}'; SECONDS=0; until [ -e {moment} ]; do ((SECONDS < 60)) || exit 1; done;"
            f" pkill -9 -u zoe; stat --format '%s bytes' {moment}"
        )
        say(f"  cut off after {done.strip()}")
        self.computer.sign_in()

    def wait_for(self, version: str) -> None:
        self.wait_until(
            lambda: (
                f"Started version {version} "
                in self.computer.user(f"cat '{DATA}/logs/desktop.log'", check=False)
            ),
            f"Version {version} did not start.",
        )

    def wait_until(self, done: Callable[[], bool], problem: str) -> None:
        end = time.monotonic() + 90
        while not done():
            if time.monotonic() > end:
                log = self.computer.user(f"tail -30 '{DATA}/logs/desktop.log'; ps -ef", False)
                raise SystemExit(f"{problem}\n{log}")
            time.sleep(0.5)

    def expect_one_file(self) -> None:
        names = self.computer.user("ls Desktop").splitlines()
        expect(names == ["My app.AppImage"], f"Files are left beside the app: {names}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"A build step failed: {error}") from error

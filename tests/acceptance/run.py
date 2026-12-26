"""Runs the acceptance scenarios in docs/requirements.md, each in an empty workspace.

uv run python tests/acceptance/run.py                 all of them, in a browser
uv run python tests/acceptance/run.py 9 2             scenarios 9 and 2
uv run python tests/acceptance/run.py 9 --window      in the desktop window
uv run python tests/acceptance/run.py 9 --enable training  with a module that is still hidden
uv run python tests/acceptance/run.py 2 --python <..> with the engine of an installed app
uv run python tests/acceptance/run.py setup           only the test of this set-up
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from nx_tasks.client import build_client
from nx_tasks.dev import DESKTOP, _test_browser, free_port, running_engine
from nx_tasks.setup import electron_ready
from nx_tasks.shell import TaskError, pnpm, run, say, start, stop

HERE = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the acceptance scenarios of R1.")
    parser.add_argument("scenario", nargs="*", help='numbers such as 9, or "setup"')
    parser.add_argument("--window", action="store_true", help="test in the desktop window")
    parser.add_argument("--enable", default="", help="hidden modules to turn on, with commas")
    parser.add_argument("--python", default=sys.executable, help="the Python that has the engine")
    args = parser.parse_args()
    os.environ["NX_PYTHON"] = args.python  # for the engine of a scenario, and for its stand-ins
    try:
        folders = [folder_of(name) for name in args.scenario] or with_tests()
        return run_all(folders, window=args.window, enable=args.enable.split(","))
    except TaskError as problem:
        say(str(problem))
        return 1


def with_tests() -> list[Path]:
    return sorted({file.parent for file in HERE.glob("*/*.scenario.ts")})


def folder_of(name: str) -> Path:
    folder = HERE / (f"scenario_{int(name):02}" if name.isdigit() else name)
    if folder not in with_tests():
        known = ", ".join(found.name for found in with_tests())
        raise TaskError(f"There is no test in {folder.name}. Folders with tests: {known}.")
    return folder


def run_all(folders: list[Path], *, window: bool, enable: list[str]) -> int:
    build_client()
    env = {"NX_CHROMIUM": "" if window else _test_browser(), "NX_E2E_WINDOW": "01"[window]}
    if window and not electron_ready():
        raise TaskError("The desktop window is not installed. Run `uv run nx setup` first.")
    built = run([*pnpm(), "--dir", DESKTOP, "run", "build" if window else "build:web"])
    if built.returncode != 0:
        raise TaskError(f"The app could not be built:\n{built.stdout}")
    failed = [folder.name for folder in folders if not run_one(folder, env, enable)]
    if failed:
        say(f"Not passed: {', '.join(failed)}")
    return 1 if failed else 0


def run_one(folder: Path, env: dict[str, str], enable: list[str]) -> bool:
    say(f"== {folder.name}")
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as data,
        running_engine(Path(data), enable=[name for name in enable if name]) as engine,
    ):
        command = [*pnpm(), "--dir", str(DESKTOP), "exec", "playwright", "test"]
        tests = start(
            [*command, "-c", str(HERE / "playwright.config.ts"), f"/{folder.name}/"],
            env={
                **env,
                **engine.env,
                "NX_WEB_PORT": str(free_port(0)),
                "NX_SCENARIO": folder.name,
            },
        )
        try:
            return tests.wait() == 0
        finally:
            stop(tests)


if __name__ == "__main__":
    sys.exit(main())

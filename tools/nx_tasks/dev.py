"""`nx dev` and `nx e2e`: start the engine and the screens together."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .client import build_client
from .setup import electron_ready
from .shell import ROOT, STATE, TaskError, pnpm, python_module, run, say, start, stop

DESKTOP = ROOT / "apps" / "desktop"
START_TIMEOUT = 60.0


@dataclass(frozen=True)
class Engine:
    """A running engine."""

    process: subprocess.Popen[str]
    url: str
    token: str

    @property
    def env(self) -> dict[str, str]:
        return {"NX_ENGINE_URL": self.url, "NX_ENGINE_TOKEN": self.token}


@contextmanager
def running_engine(
    data_dir: Path, *, enable: Sequence[str] = (), disable: Sequence[str] = ()
) -> Iterator[Engine]:
    """Start the engine on a free port, and stop it at the end of the block."""
    token = secrets.token_urlsafe(32)
    env = {
        "NX_ALLOW_FAKES": "1",
        "NX_ENABLE_MODULES": ",".join(enable),
        "NX_DISABLE_MODULES": ",".join(disable),
        # Many machines of developers have no secret store. Only a source checkout listens to this.
        "NX_TEST_SECRET_STORE": f"file:{(data_dir / 'test-secrets.json').absolute()}",
    }
    process = start(python_module("nx_engine", "--data-dir", str(data_dir)), env=env, pipe=True)
    try:
        assert process.stdin
        process.stdin.write(json.dumps({"protocol": 1, "token": token}) + "\n")
        process.stdin.flush()
        yield Engine(process, f"http://127.0.0.1:{_wait_until_ready(process)}", token)
    finally:
        if process.stdin:
            process.stdin.close()  # asks for a clean stop
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(10)
        stop(process)


def _wait_until_ready(process: subprocess.Popen[str]) -> int:
    ports: list[int] = []

    def read() -> None:
        assert process.stdout
        for line in process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                say(line.rstrip())
                continue
            if message.get("event") == "ready":
                ports.append(message["port"])
            elif message.get("event") == "failed":
                say(f"{message['detail']} {message['next_step']}")

    threading.Thread(target=read, daemon=True).start()
    deadline = time.monotonic() + START_TIMEOUT
    while not ports:
        if process.poll() is not None:
            raise TaskError("The engine stopped while it was starting. The reason is above.")
        if time.monotonic() > deadline:
            raise TaskError(f"The engine did not start within {START_TIMEOUT:.0f} seconds.")
        time.sleep(0.05)
    return ports[0]


def dev(*, web: bool, enable: Sequence[str], disable: Sequence[str]) -> int:
    """Start the app with development data in `.nx/data`, and stop everything when the window closes."""
    if not web and not electron_ready():
        raise TaskError(
            "The desktop window (Electron) is not installed. Run `uv run nx setup` to download it, "
            "or use `uv run nx dev --web` to see the same screens in a browser."
        )
    build_client()
    with running_engine(STATE / "data", enable=enable, disable=disable) as engine:
        say(f"The engine runs at {engine.url}")
        env = dict(engine.env)
        if not web and _is_root():
            say(
                "You are root, and Chromium has no sandbox for root. The window starts without one."
            )
            env["NO_SANDBOX"] = "1"  # read by electron-vite
        if web:
            port = free_port(5180)
            env["NX_WEB_PORT"] = str(port)
            say(f"Open http://127.0.0.1:{port} in a browser. Press Ctrl+C here to stop.")
        screens = start([*pnpm(), "--dir", DESKTOP, "run", "dev:web" if web else "dev"], env=env)
        try:
            while screens.poll() is None:
                if engine.process.poll() is not None:
                    raise TaskError("The engine stopped. The reason is above.")
                time.sleep(0.3)
        finally:
            stop(screens)
        return screens.returncode


def _is_root() -> bool:
    """In many containers there is no other user."""
    return sys.platform == "linux" and os.geteuid() == 0


def e2e(
    tests: Sequence[str] = (),
    *,
    need_window: bool = False,
    enable: Sequence[str] = (),
    disable: Sequence[str] = (),
) -> int:
    """Test the screens: in the desktop window when it is installed, otherwise in a browser.

    With `tests`, only these files of `apps/desktop/e2e` run.
    """
    build_client()
    window = electron_ready()
    if need_window and not window:
        raise TaskError("The desktop window (Electron) is not installed. Run `uv run nx setup`.")
    if not window:
        say(
            "The desktop window (Electron) is not installed, so the screens are tested in a browser only."
        )
    browser = _test_browser()
    if window:
        built = run([*pnpm(), "--dir", DESKTOP, "run", "build"])
        if built.returncode != 0:
            raise TaskError(f"The app could not be built:\n{built.stdout}")
    with (
        tempfile.TemporaryDirectory(prefix="nx e2e é ", ignore_cleanup_errors=True) as folder,
        running_engine(Path(folder), enable=enable, disable=disable) as engine,
    ):
        env = {
            **engine.env,
            "NX_WEB_PORT": str(free_port(0)),
            "NX_E2E_WINDOW": "1" if window else "0",
        }
        env["NX_CHROMIUM"] = browser
        suites = [start([*pnpm(), "--dir", DESKTOP, "exec", "playwright", "test", *tests], env=env)]
        try:
            if os.environ.get("CI"):
                suites[0].wait()  # The computers of GitHub are too slow for both groups at once.
            if window and not tests:
                # The tests of the desktop app itself bring a made-up engine, so they must not see this one.
                shell = ["exec", "playwright", "test", "-c", "src/main/e2e"]
                suites.append(start([*pnpm(), "--dir", DESKTOP, *shell]))
            return max(suite.wait() for suite in suites)
        finally:
            for suite in suites:
                stop(suite)


def _test_browser() -> str:
    """Return the path of a browser that this computer already has for tests, or download Playwright's own."""
    ready = os.environ.get("NX_CHROMIUM") or str(
        Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")) / "chromium"
    )
    if Path(ready).is_file():
        return ready
    result = run([*pnpm(), "--dir", DESKTOP, "exec", "playwright", "install", "chromium"])
    if result.returncode != 0:
        raise TaskError(
            "The test browser could not be downloaded. Set NX_CHROMIUM to the path of a Chromium or Chrome "
            f"on this computer, then try again.\n{result.stdout[-1500:]}"
        )
    return ""


def free_port(preferred: int) -> int:
    """Return the preferred port when nobody uses it, otherwise any free one."""
    for port in (preferred, 0):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return int(probe.getsockname()[1])
    raise TaskError("This computer has no free network port.")

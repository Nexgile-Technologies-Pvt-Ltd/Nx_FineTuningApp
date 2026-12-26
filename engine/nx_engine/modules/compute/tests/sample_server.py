"""A real SSH server for tests, on 127.0.0.1, with keys that are made for the test.

It runs as the user of the tests and needs no rights. `Cable` stands between it and the
app, and can be pulled out.
"""

from __future__ import annotations

import contextlib
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import psutil
import pytest

SSHD = shutil.which("sshd") or next(
    (path for path in ("/usr/sbin/sshd", "/sbin/sshd") if Path(path).is_file()), None
)
PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
NEEDS_SSHD = pytest.mark.skipif(
    SSHD is None or shutil.which("ssh") is None or os.name == "nt",
    reason="not run: needs the programs ssh and sshd (Ubuntu: openssh-server)",
)
PRETENDS = sys.platform != "linux" or os.environ.get("NX_PRETEND_LINUX") == "1"
"""See `pretend_linux.py`. The variable is there to try it out on Linux."""


def make_key(place: Path, password: str = "", kind: str = "ed25519") -> Path:
    place.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ssh-keygen", "-q", "-t", kind, "-N", password, "-C", "sample", "-f", str(place)],
        check=True,
    )
    return place


def send_all(number: int, name: str = "SIGKILL") -> None:
    """A signal to a program and to everything that it has started."""
    if sys.platform == "win32":
        raise NotImplementedError
    os.killpg(number, signal.Signals[name])


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class SampleServer:
    def __init__(self, folder: Path, *, greeting: str = "") -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o755)
        self.port = free_port()
        self.home = folder / "Bestände"
        """The folder of the app on the server."""
        self.host_key = make_key(folder / "host_key")
        self.user_key = make_key(folder / "user_key")
        self.greeting = greeting
        self.programs = folder / "bin"
        """Made-up programs of this server. They come before the real ones."""
        self.programs.mkdir()
        if PRETENDS:
            pretend = Path(__file__).with_name("pretend_linux.py")
            self.program("python3", f'exec "{sys.executable}" "{pretend}" "$@"')
            self.program("getconf", "echo glibc 2.39")
        self.allow(self.user_key)
        self.process: subprocess.Popen[bytes] | None = None
        self.start()

    def allow(self, *keys: Path) -> None:
        lines = [Path(f"{key}.pub").read_text() for key in keys]
        (self.folder / "authorized_keys").write_text("".join(lines))

    def program(self, name: str, text: str) -> None:
        place = self.programs / name
        place.write_text(f"#!/bin/sh\n{text}\n")
        place.chmod(0o755)

    def gpus(self, *cards: tuple[str, str, int, int], driver: str = "580.95.05") -> None:
        """Made-up GPUs: number, name, memory and free memory in MiB."""
        lines = [f"{i}, {name}, {all_}, {free}, {driver}, 8.9" for i, name, all_, free in cards]
        (self.programs / "gpus.csv").write_text("\n".join(lines) + "\n")
        # The driver keeps a little for itself.
        lines = [f"{i}, {max(0, all_ - free - 600)}" for i, _, all_, free in cards]
        (self.programs / "used.csv").write_text("\n".join(lines) + "\n")
        apps = self.programs / "apps.csv"
        apps.touch()
        self.program(
            "nvidia-smi",
            f'case "$1" in --query-gpu=uuid,memory.used) cat "{self.programs}/used.csv";; '
            f'--query-gpu=*) cat "{self.programs}/gpus.csv";; '
            f'--query-compute-apps=*) cat "{apps}";; esac',
        )

    def new_host_key(self) -> None:
        """As after a new installation of the server."""
        self.stop()
        for name in ("host_key", "host_key.pub"):
            (self.folder / name).unlink()
        make_key(self.host_key)
        self.start()

    def start(self) -> None:
        settings = [
            f"Port {self.port}",
            "ListenAddress 127.0.0.1",
            f"HostKey {self.host_key}",
            f"AuthorizedKeysFile {self.folder / 'authorized_keys'}",
            f"PidFile {self.folder / 'pid'}",
            "StrictModes no",
            "UsePAM no",
            "PasswordAuthentication no",
            "PermitRootLogin yes",
            "AllowTcpForwarding yes",
            f"SetEnv NX_SAMPLE_GREETING={self.greeting or '-'} PATH={self.programs}:{PATH}",
        ]
        if PRETENDS:
            # The shell of a user can put its own programs first, as on the Mac of GitHub. Then the
            # real Python of the Mac would answer, and not the one that plays Linux.
            path = f"{self.programs}:{PATH}"
            again = f'PATH="{path}" exec /bin/sh -c "$SSH_ORIGINAL_COMMAND"'
            settings.append(f"ForceCommand {again}")
        (self.folder / "sshd_config").write_text("\n".join(settings) + "\n")
        if sys.platform != "win32" and os.geteuid() == 0:
            Path("/run/sshd").mkdir(exist_ok=True)
        assert SSHD
        self.process = subprocess.Popen(
            [SSHD, "-D", "-e", "-f", str(self.folder / "sshd_config")],
            stdout=subprocess.DEVNULL,
            stderr=(self.folder / "sshd.log").open("ab"),
        )
        until = time.monotonic() + 10
        while time.monotonic() < until:
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", self.port)):
                return
            time.sleep(0.05)
        raise AssertionError((self.folder / "sshd.log").read_text())

    def stop(self) -> None:
        """The server and every open connection end. Programs that were started go on."""
        if self.process is None:
            return
        found = [psutil.Process(self.process.pid)]
        with contextlib.suppress(psutil.Error):
            found += found[0].children(recursive=True)
        for process in found:
            with contextlib.suppress(psutil.Error):
                if process.pid == self.process.pid or "sshd" in process.name():
                    process.kill()
        self.process.wait()
        self.process = None


class Cable:
    """Passes everything on to the server until somebody pulls it out."""

    def __init__(self, to: int) -> None:
        self._to = to
        self._in = True
        self._open = True
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = int(self._listener.getsockname()[1])
        threading.Thread(target=self._serve, daemon=True).start()

    def pull(self) -> None:
        """Nothing goes through, and nobody is told."""
        self._in = False

    def plug_in(self) -> None:
        self._in = True

    def close(self) -> None:
        self._open = False
        self._listener.close()

    def _serve(self) -> None:
        while self._open:
            try:
                near, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._pass_on, args=(near,), daemon=True).start()

    def _pass_on(self, near: socket.socket) -> None:
        dead = not self._in
        try:
            far = socket.create_connection(("127.0.0.1", self._to))
        except OSError:  # The server is off.
            near.close()
            return
        with near, far:
            ways: dict[Any, socket.socket] = {near: far, far: near}
            while self._open:
                ready, _, _ = select.select(list(ways), [], [], 0.05)
                # A connection from before does not come back to life in the network either:
                # its packets are lost. Then one side gives up.
                dead = dead or not self._in
                if dead:
                    time.sleep(0.05)
                    continue
                for one in ready:
                    data = one.recv(65536)
                    if not data:
                        return
                    ways[one].sendall(data)
